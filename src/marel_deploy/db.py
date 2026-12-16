from __future__ import annotations

import copy
import json
import re
import secrets
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

MAC_RE = re.compile(r"^[0-9a-f]{2}(:[0-9a-f]{2}){5}$")

VALID_STATES = (
    "queued",
    "pxe_served",
    "winpe_booted",
    "winpe_gui_ready",
    "deploy_started",
    "image_applied",
    "os_first_boot",
    "post_install_done",
    "install_complete",
    "completed",
    "cancelled",
    "failed",
)

VALID_MODES = ("winpe_test", "winpe_gui", "winpe_gui_smoke", "deploy", "full_install", "boot_item")
VALID_LIVE_BUNDLE_STATUSES = ("pending", "running", "completed", "failed")
REDACT_STATES = {"install_complete", "completed", "cancelled"}

PHASE4C_WINGET_APPS: tuple[dict[str, Any], ...] = (
    {"id": "cpu-z", "name": "CPU-Z", "category": "service_runtime", "winget_id": "CPUID.CPU-Z", "sort_order": 240},
    {"id": "gpu-z", "name": "GPU-Z", "category": "service_runtime", "winget_id": "TechPowerUp.GPU-Z", "sort_order": 250},
    {"id": "rufus", "name": "Rufus", "category": "service_runtime", "winget_id": "Rufus.Rufus", "sort_order": 260},
    {"id": "powertoys", "name": "Microsoft PowerToys", "category": "service_runtime", "winget_id": "Microsoft.PowerToys", "sort_order": 270},
    {"id": "teracopy", "name": "TeraCopy", "category": "service_runtime", "winget_id": "CodeSector.TeraCopy", "sort_order": 280},
    {"id": "putty", "name": "PuTTY (SSH / Serial)", "category": "remote", "winget_id": "PuTTY.PuTTY", "sort_order": 290},
    {"id": "winscp", "name": "WinSCP (SFTP / SCP)", "category": "remote", "winget_id": "WinSCP.WinSCP", "sort_order": 300},
    {"id": "wireguard", "name": "WireGuard VPN", "category": "remote", "winget_id": "WireGuard.WireGuard", "sort_order": 310},
    {"id": "bitwarden", "name": "Bitwarden", "category": "security", "winget_id": "Bitwarden.Bitwarden", "sort_order": 320},
    {"id": "gimp", "name": "GIMP", "category": "graphics_media", "winget_id": "GIMP.GIMP", "sort_order": 330},
    {"id": "paintdotnet", "name": "Paint.NET", "category": "graphics_media", "winget_id": "dotPDNLLC.paintdotnet", "sort_order": 340},
    {"id": "obs-studio", "name": "OBS Studio", "category": "graphics_media", "winget_id": "OBSProject.OBSStudio", "sort_order": 350},
    {"id": "vscode", "name": "Visual Studio Code", "category": "dev_admin", "winget_id": "Microsoft.VisualStudioCode", "sort_order": 360},
    {"id": "git", "name": "Git pre Windows", "category": "dev_admin", "winget_id": "Git.Git", "sort_order": 370},
)


def normalize_mac(raw: str) -> str:
    cleaned = raw.strip().lower().replace("-", ":")
    if len(cleaned) == 12 and all(c in "0123456789abcdef" for c in cleaned):
        cleaned = ":".join(cleaned[i : i + 2] for i in range(0, 12, 2))
    if not MAC_RE.match(cleaned):
        raise ValueError(f"Invalid MAC address: {raw!r}")
    return cleaned


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def redact_job_config(job_config: dict[str, Any] | None) -> dict[str, Any]:
    """Irreversibly strip/redact passwords while keeping account names and roles for audit."""
    if not job_config or not isinstance(job_config, dict):
        return {}
    out = copy.deepcopy(job_config)
    redacted_accounts: list[dict[str, Any]] = []
    for acc in out.get("accounts") or []:
        if not isinstance(acc, dict):
            continue
        pw = acc.get("password")
        had_pw = bool(pw) and pw != "[REDACTED]"
        redacted_accounts.append(
            {
                "username": str(acc.get("username") or ""),
                "role": str(acc.get("role") or "standard"),
                "password": "[REDACTED]" if (had_pw or pw == "[REDACTED]") else None,
                "require_password_change": bool(acc.get("require_password_change", False)),
            }
        )
    out["accounts"] = redacted_accounts
    out["credentials_redacted"] = True
    out["redacted_at"] = utc_now_iso()
    return out


def sanitize_job_config_for_api(job_config: dict[str, Any] | None) -> dict[str, Any]:
    """Never expose plaintext passwords in API responses or logs."""
    if not job_config or not isinstance(job_config, dict):
        return {}
    out = copy.deepcopy(job_config)
    safe_accounts: list[dict[str, Any]] = []
    for acc in out.get("accounts") or []:
        if not isinstance(acc, dict):
            continue
        pw = acc.get("password")
        is_redacted = pw == "[REDACTED]"
        has_pw = bool(pw) and not is_redacted
        safe_accounts.append(
            {
                "username": str(acc.get("username") or ""),
                "role": str(acc.get("role") or "standard"),
                "password": "[REDACTED]" if is_redacted else ("***" if has_pw else ""),
                "has_password": has_pw,
                "require_password_change": bool(acc.get("require_password_change", False)),
            }
        )
    out["accounts"] = safe_accounts
    return out


def _safe_event_job_summary(job_config: dict[str, Any] | None) -> dict[str, Any]:
    if not job_config:
        return {}
    return {
        "os_id": job_config.get("os_id"),
        "tpm_bypass": bool(job_config.get("tpm_bypass", False)),
        "allow_online_winget": bool(job_config.get("allow_online_winget", False)),
        "selected_apps_count": len(job_config.get("selected_apps") or []),
        "accounts": [
            {"username": a.get("username"), "role": a.get("role")}
            for a in (job_config.get("accounts") or [])
            if isinstance(a, dict)
        ],
    }


class StateStore:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._conn() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS deploy_queue (
                    mac TEXT PRIMARY KEY,
                    profile TEXT NOT NULL,
                    hostname TEXT NOT NULL,
                    mode TEXT NOT NULL DEFAULT 'winpe_test',
                    auto_boot INTEGER NOT NULL DEFAULT 1,
                    status TEXT NOT NULL DEFAULT 'queued',
                    notes TEXT DEFAULT '',
                    last_ip TEXT DEFAULT '',
                    metadata_json TEXT DEFAULT '{}',
                    job_config_json TEXT DEFAULT '{}',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS deploy_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    mac TEXT NOT NULL,
                    state TEXT NOT NULL,
                    ip TEXT DEFAULT '',
                    message TEXT DEFAULT '',
                    details_json TEXT DEFAULT '{}',
                    created_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_deploy_events_mac
                    ON deploy_events (mac, id DESC);

                CREATE TABLE IF NOT EXISTS os_catalog_items (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    category TEXT NOT NULL,
                    sort_order INTEGER NOT NULL DEFAULT 100,
                    available INTEGER NOT NULL DEFAULT 0,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    boot_type TEXT DEFAULT '',
                    wim_path TEXT DEFAULT '',
                    wim_index INTEGER NOT NULL DEFAULT 1,
                    kernel_url TEXT DEFAULT '',
                    initrd_url TEXT DEFAULT '',
                    boot_args TEXT DEFAULT '',
                    sha256 TEXT DEFAULT '',
                    size_bytes INTEGER NOT NULL DEFAULT 0,
                    notes TEXT DEFAULT '',
                    extra_json TEXT DEFAULT '{}',
                    is_builtin INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS app_catalog_items (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    category TEXT NOT NULL DEFAULT 'service_runtime',
                    sort_order INTEGER NOT NULL DEFAULT 100,
                    install_source TEXT NOT NULL DEFAULT 'local_cache',
                    filename TEXT DEFAULT '',
                    sha256 TEXT DEFAULT '',
                    size_bytes INTEGER NOT NULL DEFAULT 0,
                    silent_args TEXT DEFAULT '',
                    winget_id TEXT DEFAULT '',
                    enabled INTEGER NOT NULL DEFAULT 1,
                    extra_json TEXT DEFAULT '{}',
                    is_builtin INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS app_presets (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    description TEXT DEFAULT '',
                    sort_order INTEGER NOT NULL DEFAULT 100,
                    app_ids_json TEXT NOT NULL DEFAULT '[]',
                    is_builtin INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS iso_import_tasks (
                    task_id TEXT PRIMARY KEY,
                    filename TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'running',
                    percent INTEGER NOT NULL DEFAULT 0,
                    message TEXT DEFAULT '',
                    result_json TEXT DEFAULT '{}',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS schema_migrations (
                    id TEXT PRIMARY KEY,
                    applied_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS live_app_bundles (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    pin TEXT NOT NULL,
                    label TEXT DEFAULT '',
                    app_ids_json TEXT NOT NULL DEFAULT '[]',
                    create_toolbox_shortcut INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    used_count INTEGER NOT NULL DEFAULT 0,
                    last_status TEXT NOT NULL DEFAULT 'pending',
                    last_hostname TEXT DEFAULT '',
                    last_client_ip TEXT DEFAULT ''
                );

                CREATE INDEX IF NOT EXISTS idx_live_app_bundles_pin
                    ON live_app_bundles (pin, id DESC);
                """
            )
            cols = {row["name"] for row in conn.execute("PRAGMA table_info(deploy_queue)").fetchall()}
            if "job_config_json" not in cols:
                conn.execute("ALTER TABLE deploy_queue ADD COLUMN job_config_json TEXT DEFAULT '{}'")

    def upsert_queue_entry(
        self,
        mac: str,
        profile: str,
        hostname: str = "",
        mode: str = "winpe_test",
        auto_boot: bool = True,
        notes: str = "",
        job_config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        norm = normalize_mac(mac)
        if mode not in VALID_MODES:
            raise ValueError(f"Invalid deploy mode: {mode!r}")
        now = utc_now_iso()
        host = hostname.strip() or f"PC-{norm.replace(':', '')[-6:].upper()}"
        cfg_dict = copy.deepcopy(job_config) if job_config else {}
        if cfg_dict:
            cfg_dict["hostname"] = host
            cfg_dict["credentials_redacted"] = False

        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO deploy_queue (
                    mac, profile, hostname, mode, auto_boot, status, notes, job_config_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, 'queued', ?, ?, ?, ?)
                ON CONFLICT(mac) DO UPDATE SET
                    profile = excluded.profile,
                    hostname = excluded.hostname,
                    mode = excluded.mode,
                    auto_boot = excluded.auto_boot,
                    status = 'queued',
                    notes = excluded.notes,
                    metadata_json = '{}',
                    job_config_json = excluded.job_config_json,
                    updated_at = excluded.updated_at
                """,
                (norm, profile, host, mode, 1 if auto_boot else 0, notes, json.dumps(cfg_dict), now, now),
            )
            event_details: dict[str, Any] = {"profile": profile, "mode": mode, "auto_boot": auto_boot}
            if cfg_dict:
                event_details["job"] = _safe_event_job_summary(cfg_dict)
            conn.execute(
                """
                INSERT INTO deploy_events (mac, state, message, details_json, created_at)
                VALUES (?, 'queued', ?, ?, ?)
                """,
                (
                    norm,
                    f"Queued profile={profile} mode={mode}",
                    json.dumps(event_details),
                    now,
                ),
            )
        return self.get_queue_entry(norm, include_secrets=False)  # type: ignore[return-value]

    def get_queue_entry(self, mac: str, include_secrets: bool = False) -> dict[str, Any] | None:
        norm = normalize_mac(mac)
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM deploy_queue WHERE mac = ?", (norm,)).fetchone()
            return self._row_to_dict(row, include_secrets=include_secrets) if row else None

    def list_queue(self) -> list[dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute("SELECT * FROM deploy_queue ORDER BY updated_at DESC").fetchall()
            return [self._row_to_dict(r, include_secrets=False) for r in rows]

    def list_clients(self) -> list[dict[str, Any]]:
        entries = self.list_queue()
        for entry in entries:
            entry["platform"] = self.get_last_known_platform(entry["mac"])
        return entries

    def cancel_job(self, mac: str) -> dict[str, Any] | None:
        norm = normalize_mac(mac)
        now = utc_now_iso()
        with self._conn() as conn:
            existing = conn.execute("SELECT * FROM deploy_queue WHERE mac = ?", (norm,)).fetchone()
            if existing is None:
                return None
            try:
                raw_cfg = json.loads(existing["job_config_json"] or "{}")
            except json.JSONDecodeError:
                raw_cfg = {}
            redacted = redact_job_config(raw_cfg)
            conn.execute(
                """
                UPDATE deploy_queue
                SET status = 'cancelled',
                    auto_boot = 0,
                    job_config_json = ?,
                    updated_at = ?
                WHERE mac = ?
                """,
                (json.dumps(redacted), now, norm),
            )
            conn.execute(
                """
                INSERT INTO deploy_events (mac, state, message, details_json, created_at)
                VALUES (?, 'cancelled', ?, ?, ?)
                """,
                (
                    norm,
                    "Job cancelled and credentials redacted",
                    json.dumps({"credentials_redacted": True}),
                    now,
                ),
            )
        return self.get_queue_entry(norm, include_secrets=False)

    def delete_queue_entry(self, mac: str) -> bool:
        norm = normalize_mac(mac)
        now = utc_now_iso()
        with self._conn() as conn:
            existing = conn.execute("SELECT * FROM deploy_queue WHERE mac = ?", (norm,)).fetchone()
            if existing is None:
                return False
            try:
                raw_cfg = json.loads(existing["job_config_json"] or "{}")
            except json.JSONDecodeError:
                raw_cfg = {}
            redacted = redact_job_config(raw_cfg)
            conn.execute(
                "UPDATE deploy_queue SET job_config_json = ?, auto_boot = 0 WHERE mac = ?",
                (json.dumps(redacted), norm),
            )
            cur = conn.execute("DELETE FROM deploy_queue WHERE mac = ?", (norm,))
            conn.execute(
                """
                INSERT INTO deploy_events (mac, state, message, details_json, created_at)
                VALUES (?, 'cancelled', ?, ?, ?)
                """,
                (
                    norm,
                    "Job deleted from queue (credentials purged)",
                    json.dumps({"credentials_redacted": True}),
                    now,
                ),
            )
            return cur.rowcount > 0

    def record_status(
        self,
        mac: str,
        state: str,
        ip: str = "",
        message: str = "",
        details: dict[str, Any] | None = None,
        profile: str | None = None,
    ) -> dict[str, Any]:
        norm = normalize_mac(mac)
        if state not in VALID_STATES:
            raise ValueError(f"Invalid FSM state: {state!r}")
        now = utc_now_iso()
        details_dict = details or {}
        with self._conn() as conn:
            existing = conn.execute("SELECT * FROM deploy_queue WHERE mac = ?", (norm,)).fetchone()
            if existing is None:
                host = f"PC-{norm.replace(':', '')[-6:].upper()}"
                conn.execute(
                    """
                    INSERT INTO deploy_queue (
                        mac, profile, hostname, mode, auto_boot, status, notes, last_ip, metadata_json, job_config_json, created_at, updated_at
                    ) VALUES (?, ?, ?, 'winpe_test', 0, ?, 'auto-created via webhook', ?, ?, '{}', ?, ?)
                    """,
                    (norm, profile or "win11-ltsc-2024", host, state, ip, json.dumps(details_dict), now, now),
                )
            else:
                merged_meta = {}
                try:
                    merged_meta = json.loads(existing["metadata_json"] or "{}")
                except json.JSONDecodeError:
                    merged_meta = {}
                merged_meta.update(details_dict)

                try:
                    raw_cfg = json.loads(existing["job_config_json"] or "{}")
                except json.JSONDecodeError:
                    raw_cfg = {}

                # Once an image is applied or post-install finished, disable auto_boot to prevent re-wipe loops
                auto_boot = existing["auto_boot"]
                queue_status = state
                if state in ("image_applied", "os_first_boot", "post_install_done", "install_complete", "completed", "cancelled"):
                    auto_boot = 0
                elif state == "winpe_gui_ready" and existing["mode"] == "winpe_gui_smoke":
                    auto_boot = 0
                elif state in ("pxe_served", "failed") and existing["mode"] == "boot_item":
                    auto_boot = 0
                if state == "install_complete":
                    queue_status = "completed"
                if state in REDACT_STATES and raw_cfg:
                    raw_cfg = redact_job_config(raw_cfg)

                conn.execute(
                    """
                    UPDATE deploy_queue
                    SET status = ?,
                        auto_boot = ?,
                        last_ip = CASE WHEN ? != '' THEN ? ELSE last_ip END,
                        metadata_json = ?,
                        job_config_json = ?,
                        updated_at = ?
                    WHERE mac = ?
                    """,
                    (queue_status, auto_boot, ip, ip, json.dumps(merged_meta), json.dumps(raw_cfg), now, norm),
                )
            conn.execute(
                """
                INSERT INTO deploy_events (mac, state, ip, message, details_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (norm, state, ip, message, json.dumps(details_dict), now),
            )
        return self.get_queue_entry(norm, include_secrets=False)  # type: ignore[return-value]

    def get_last_known_platform(self, mac: str) -> str:
        norm = normalize_mac(mac)
        entry = self.get_queue_entry(norm, include_secrets=False)
        if entry:
            plat = str(entry.get("metadata", {}).get("platform") or "").strip().lower()
            if plat in ("efi", "pcbios"):
                return plat
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT details_json FROM deploy_events WHERE mac = ? ORDER BY id DESC LIMIT 15",
                (norm,),
            ).fetchall()
            for r in rows:
                try:
                    det = json.loads(r["details_json"] or "{}")
                except json.JSONDecodeError:
                    continue
                plat = str(det.get("platform") or "").strip().lower()
                if plat in ("efi", "pcbios"):
                    return plat
        return ""

    def get_deploy_elapsed_seconds(self, mac: str) -> int | None:
        norm = normalize_mac(mac)
        with self._conn() as conn:
            row = conn.execute(
                """
                SELECT created_at FROM deploy_events
                WHERE mac = ? AND state IN ('deploy_started', 'pxe_served')
                ORDER BY CASE WHEN state = 'deploy_started' THEN 0 ELSE 1 END, id DESC
                LIMIT 1
                """,
                (norm,),
            ).fetchone()
            if not row:
                return None
            started = datetime.fromisoformat(row["created_at"])
            now = datetime.now(timezone.utc)
            return max(0, int((now - started).total_seconds()))

    def list_events(self, mac: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        limit = max(1, min(limit, 500))
        with self._conn() as conn:
            if mac:
                norm = normalize_mac(mac)
                rows = conn.execute(
                    "SELECT * FROM deploy_events WHERE mac = ? ORDER BY id DESC LIMIT ?",
                    (norm, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM deploy_events ORDER BY id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                try:
                    d["details"] = json.loads(d.pop("details_json") or "{}")
                except json.JSONDecodeError:
                    d["details"] = {}
                out.append(d)
            return out

    @staticmethod
    def _row_to_dict(row: sqlite3.Row, include_secrets: bool = False) -> dict[str, Any]:
        d = dict(row)
        d["auto_boot"] = bool(d["auto_boot"])
        try:
            d["metadata"] = json.loads(d.pop("metadata_json") or "{}")
        except json.JSONDecodeError:
            d["metadata"] = {}
        try:
            raw_job_cfg = json.loads(d.pop("job_config_json", "{}") or "{}")
        except json.JSONDecodeError:
            raw_job_cfg = {}
        d["job_config"] = raw_job_cfg if include_secrets else sanitize_job_config_for_api(raw_job_cfg)
        return d

    # ------------------------------------------------------------------
    # OS Catalog CRUD (Phase 4B)
    # ------------------------------------------------------------------

    @staticmethod
    def _os_row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["available"] = bool(d["available"])
        d["enabled"] = bool(d["enabled"])
        d["is_builtin"] = bool(d["is_builtin"])
        try:
            extra = json.loads(d.pop("extra_json", "{}") or "{}")
            if not isinstance(extra, dict):
                extra = {}
        except json.JSONDecodeError:
            extra = {}
        d["extra"] = extra
        return d

    def count_os_catalog_items(self) -> int:
        with self._conn() as conn:
            row = conn.execute("SELECT COUNT(*) AS cnt FROM os_catalog_items").fetchone()
            return int(row["cnt"]) if row else 0

    def list_os_catalog_items(self, include_disabled: bool = False) -> list[dict[str, Any]]:
        with self._conn() as conn:
            if include_disabled:
                rows = conn.execute(
                    "SELECT * FROM os_catalog_items ORDER BY category ASC, sort_order ASC, created_at ASC"
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM os_catalog_items WHERE enabled = 1 ORDER BY category ASC, sort_order ASC, created_at ASC"
                ).fetchall()
            return [self._os_row_to_dict(r) for r in rows]

    def get_os_catalog_item(self, item_id: str) -> dict[str, Any] | None:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM os_catalog_items WHERE id = ?", (item_id,)).fetchone()
            return self._os_row_to_dict(row) if row else None

    def upsert_os_catalog_item(self, item: dict[str, Any]) -> dict[str, Any]:
        now = str(item.get("created_at") or utc_now_iso())
        extra = item.get("extra") if isinstance(item.get("extra"), dict) else {}
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO os_catalog_items (
                    id, name, category, sort_order, available, enabled, boot_type,
                    wim_path, wim_index, kernel_url, initrd_url, boot_args,
                    sha256, size_bytes, notes, extra_json, is_builtin, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    name = excluded.name,
                    category = excluded.category,
                    sort_order = excluded.sort_order,
                    available = excluded.available,
                    enabled = excluded.enabled,
                    boot_type = excluded.boot_type,
                    wim_path = excluded.wim_path,
                    wim_index = excluded.wim_index,
                    kernel_url = excluded.kernel_url,
                    initrd_url = excluded.initrd_url,
                    boot_args = excluded.boot_args,
                    sha256 = excluded.sha256,
                    size_bytes = excluded.size_bytes,
                    notes = excluded.notes,
                    extra_json = excluded.extra_json,
                    is_builtin = excluded.is_builtin
                """,
                (
                    str(item["id"]),
                    str(item["name"]),
                    str(item["category"]),
                    int(item.get("sort_order", 100)),
                    1 if item.get("available", False) else 0,
                    1 if item.get("enabled", True) else 0,
                    str(item.get("boot_type") or ""),
                    str(item.get("wim_path") or "").lstrip("/"),
                    int(item.get("wim_index") or 1),
                    str(item.get("kernel_url") or "").lstrip("/"),
                    str(item.get("initrd_url") or "").lstrip("/"),
                    str(item.get("boot_args") or ""),
                    str(item.get("sha256") or ""),
                    int(item.get("size_bytes") or 0),
                    str(item.get("notes") or ""),
                    json.dumps(extra),
                    1 if item.get("is_builtin", False) else 0,
                    now,
                ),
            )
        return self.get_os_catalog_item(str(item["id"]))  # type: ignore[return-value]

    def update_os_catalog_item(self, item_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
        existing = self.get_os_catalog_item(item_id)
        if not existing:
            return None
        extra = dict(existing.get("extra") or {})
        extra["user_modified"] = True
        if "extra" in updates and isinstance(updates["extra"], dict):
            extra.update(updates["extra"])

        merged = {
            "id": existing["id"],
            "name": updates.get("name", existing["name"]),
            "category": updates.get("category", existing["category"]),
            "sort_order": updates.get("sort_order", existing["sort_order"]),
            "available": updates.get("available", existing["available"]),
            "enabled": updates.get("enabled", existing["enabled"]),
            "boot_type": updates.get("boot_type", existing["boot_type"]),
            "wim_path": updates.get("wim_path", existing["wim_path"]),
            "wim_index": updates.get("wim_index", existing["wim_index"]),
            "kernel_url": updates.get("kernel_url", existing["kernel_url"]),
            "initrd_url": updates.get("initrd_url", existing["initrd_url"]),
            "boot_args": updates.get("boot_args", existing["boot_args"]),
            "sha256": updates.get("sha256", existing["sha256"]),
            "size_bytes": updates.get("size_bytes", existing["size_bytes"]),
            "notes": updates.get("notes", existing["notes"]),
            "extra": extra,
            "is_builtin": existing["is_builtin"],
            "created_at": existing["created_at"],
        }
        return self.upsert_os_catalog_item(merged)

    def reorder_os_catalog_items(self, orders: list[tuple[str, int]]) -> int:
        updated = 0
        with self._conn() as conn:
            for item_id, sort_order in orders:
                cur = conn.execute(
                    "UPDATE os_catalog_items SET sort_order = ? WHERE id = ?",
                    (int(sort_order), str(item_id)),
                )
                updated += cur.rowcount
        return updated

    def delete_os_catalog_item(self, item_id: str) -> bool:
        with self._conn() as conn:
            cur = conn.execute("DELETE FROM os_catalog_items WHERE id = ?", (item_id,))
            return cur.rowcount > 0

    # ------------------------------------------------------------------
    # App Catalog CRUD (Phase 4B)
    # ------------------------------------------------------------------

    @staticmethod
    def _app_row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["enabled"] = bool(d["enabled"])
        d["is_builtin"] = bool(d["is_builtin"])
        try:
            extra = json.loads(d.pop("extra_json", "{}") or "{}")
            if not isinstance(extra, dict):
                extra = {}
        except json.JSONDecodeError:
            extra = {}
        d["extra"] = extra
        return d

    def count_app_catalog_items(self) -> int:
        with self._conn() as conn:
            row = conn.execute("SELECT COUNT(*) AS cnt FROM app_catalog_items").fetchone()
            return int(row["cnt"]) if row else 0

    def list_app_catalog_items(self, include_disabled: bool = False) -> list[dict[str, Any]]:
        with self._conn() as conn:
            if include_disabled:
                rows = conn.execute(
                    "SELECT * FROM app_catalog_items ORDER BY sort_order ASC, created_at ASC"
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM app_catalog_items WHERE enabled = 1 ORDER BY sort_order ASC, created_at ASC"
                ).fetchall()
            return [self._app_row_to_dict(r) for r in rows]

    def get_app_catalog_item(self, app_id: str) -> dict[str, Any] | None:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM app_catalog_items WHERE id = ?", (app_id,)).fetchone()
            return self._app_row_to_dict(row) if row else None

    def upsert_app_catalog_item(self, item: dict[str, Any]) -> dict[str, Any]:
        now = str(item.get("created_at") or utc_now_iso())
        extra = item.get("extra") if isinstance(item.get("extra"), dict) else {}
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO app_catalog_items (
                    id, name, category, sort_order, install_source, filename,
                    sha256, size_bytes, silent_args, winget_id, enabled,
                    extra_json, is_builtin, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    name = excluded.name,
                    category = excluded.category,
                    sort_order = excluded.sort_order,
                    install_source = excluded.install_source,
                    filename = excluded.filename,
                    sha256 = excluded.sha256,
                    size_bytes = excluded.size_bytes,
                    silent_args = excluded.silent_args,
                    winget_id = excluded.winget_id,
                    enabled = excluded.enabled,
                    extra_json = excluded.extra_json,
                    is_builtin = excluded.is_builtin
                """,
                (
                    str(item["id"]),
                    str(item["name"]),
                    str(item.get("category") or "service_runtime"),
                    int(item.get("sort_order", 100)),
                    str(item.get("install_source") or "local_cache"),
                    str(item.get("filename") or ""),
                    str(item.get("sha256") or ""),
                    int(item.get("size_bytes") or 0),
                    str(item.get("silent_args") or ""),
                    str(item.get("winget_id") or ""),
                    1 if item.get("enabled", True) else 0,
                    json.dumps(extra),
                    1 if item.get("is_builtin", False) else 0,
                    now,
                ),
            )
        return self.get_app_catalog_item(str(item["id"]))  # type: ignore[return-value]

    def is_migration_applied(self, migration_id: str) -> bool:
        with self._conn() as conn:
            row = conn.execute("SELECT 1 FROM schema_migrations WHERE id = ?", (migration_id,)).fetchone()
            return row is not None

    def mark_migration_applied(self, migration_id: str) -> None:
        now = utc_now_iso()
        with self._conn() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO schema_migrations (id, applied_at) VALUES (?, ?)",
                (migration_id, now),
            )

    def insert_app_catalog_item_if_missing(self, item: dict[str, Any]) -> bool:
        now = str(item.get("created_at") or utc_now_iso())
        extra = item.get("extra") if isinstance(item.get("extra"), dict) else {}
        with self._conn() as conn:
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO app_catalog_items (
                    id, name, category, sort_order, install_source, filename,
                    sha256, size_bytes, silent_args, winget_id, enabled,
                    extra_json, is_builtin, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(item["id"]),
                    str(item["name"]),
                    str(item.get("category") or "service_runtime"),
                    int(item.get("sort_order", 100)),
                    str(item.get("install_source") or "local_cache"),
                    str(item.get("filename") or ""),
                    str(item.get("sha256") or ""),
                    int(item.get("size_bytes") or 0),
                    str(item.get("silent_args") or ""),
                    str(item.get("winget_id") or ""),
                    1 if item.get("enabled", True) else 0,
                    json.dumps(extra),
                    1 if item.get("is_builtin", False) else 0,
                    now,
                ),
            )
            return cur.rowcount > 0

    def seed_phase4c_winget_apps(self) -> int:
        migration_id = "phase4c_winget_14"
        if self.is_migration_applied(migration_id):
            return 0
        added = 0
        default_extra = {
            "installer_type": "exe",
            "default_presets": [],
            "vm_only": False,
            "supports_custom_config": False,
            "core": False,
        }
        for spec in PHASE4C_WINGET_APPS:
            inserted = self.insert_app_catalog_item_if_missing(
                {
                    "id": spec["id"],
                    "name": spec["name"],
                    "category": spec["category"],
                    "sort_order": spec["sort_order"],
                    "install_source": "winget",
                    "filename": "",
                    "sha256": "",
                    "size_bytes": 0,
                    "silent_args": "",
                    "winget_id": spec["winget_id"],
                    "enabled": True,
                    "extra": dict(default_extra),
                    "is_builtin": True,
                }
            )
            if inserted:
                added += 1
        self.mark_migration_applied(migration_id)
        return added

    def update_app_catalog_item(self, app_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
        existing = self.get_app_catalog_item(app_id)
        if not existing:
            return None
        extra = dict(existing.get("extra") or {})
        if "extra" in updates and isinstance(updates["extra"], dict):
            extra.update(updates["extra"])
        merged = {
            "id": existing["id"],
            "name": updates.get("name", existing["name"]),
            "category": updates.get("category", existing["category"]),
            "sort_order": updates.get("sort_order", existing["sort_order"]),
            "install_source": updates.get("install_source", existing["install_source"]),
            "filename": updates.get("filename", existing["filename"]),
            "sha256": updates.get("sha256", existing["sha256"]),
            "size_bytes": updates.get("size_bytes", existing["size_bytes"]),
            "silent_args": updates.get("silent_args", existing["silent_args"]),
            "winget_id": updates.get("winget_id", existing["winget_id"]),
            "enabled": updates.get("enabled", existing["enabled"]),
            "extra": extra,
            "is_builtin": existing["is_builtin"],
            "created_at": existing["created_at"],
        }
        return self.upsert_app_catalog_item(merged)

    def delete_app_catalog_item(self, app_id: str) -> bool:
        with self._conn() as conn:
            cur = conn.execute("DELETE FROM app_catalog_items WHERE id = ?", (app_id,))
            if cur.rowcount > 0:
                rows = conn.execute("SELECT id, app_ids_json FROM app_presets").fetchall()
                for row in rows:
                    try:
                        app_ids = json.loads(row["app_ids_json"] or "[]")
                    except json.JSONDecodeError:
                        app_ids = []
                    if app_id in app_ids:
                        cleaned = [a for a in app_ids if a != app_id]
                        conn.execute(
                            "UPDATE app_presets SET app_ids_json = ? WHERE id = ?",
                            (json.dumps(cleaned), row["id"]),
                        )
            return cur.rowcount > 0

    # ------------------------------------------------------------------
    # App Presets CRUD (Phase 4B)
    # ------------------------------------------------------------------

    @staticmethod
    def _preset_row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["is_builtin"] = bool(d["is_builtin"])
        try:
            apps = json.loads(d.pop("app_ids_json", "[]") or "[]")
            if not isinstance(apps, list):
                apps = []
        except json.JSONDecodeError:
            apps = []
        d["apps"] = [str(x) for x in apps]
        return d

    def count_app_presets(self) -> int:
        with self._conn() as conn:
            row = conn.execute("SELECT COUNT(*) AS cnt FROM app_presets").fetchone()
            return int(row["cnt"]) if row else 0

    def list_app_presets(self) -> list[dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute("SELECT * FROM app_presets ORDER BY sort_order ASC, id ASC").fetchall()
            return [self._preset_row_to_dict(r) for r in rows]

    def get_app_preset(self, preset_id: str) -> dict[str, Any] | None:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM app_presets WHERE id = ?", (preset_id,)).fetchone()
            return self._preset_row_to_dict(row) if row else None

    def upsert_app_preset(self, preset: dict[str, Any]) -> dict[str, Any]:
        app_ids = [str(x) for x in (preset.get("apps") or [])]
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO app_presets (id, name, description, sort_order, app_ids_json, is_builtin)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    name = excluded.name,
                    description = excluded.description,
                    sort_order = excluded.sort_order,
                    app_ids_json = excluded.app_ids_json,
                    is_builtin = excluded.is_builtin
                """,
                (
                    str(preset["id"]),
                    str(preset["name"]),
                    str(preset.get("description") or ""),
                    int(preset.get("sort_order", 100)),
                    json.dumps(app_ids),
                    1 if preset.get("is_builtin", False) else 0,
                ),
            )
        return self.get_app_preset(str(preset["id"]))  # type: ignore[return-value]

    def update_app_preset(self, preset_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
        existing = self.get_app_preset(preset_id)
        if not existing:
            return None
        merged = {
            "id": existing["id"],
            "name": updates.get("name", existing["name"]),
            "description": updates.get("description", existing["description"]),
            "sort_order": updates.get("sort_order", existing["sort_order"]),
            "apps": updates.get("apps", existing["apps"]),
            "is_builtin": existing["is_builtin"],
        }
        return self.upsert_app_preset(merged)

    def delete_app_preset(self, preset_id: str) -> bool:
        with self._conn() as conn:
            cur = conn.execute("DELETE FROM app_presets WHERE id = ?", (preset_id,))
            return cur.rowcount > 0

    # ------------------------------------------------------------------
    # ISO Import Tasks (Phase 4B)
    # ------------------------------------------------------------------

    @staticmethod
    def _task_row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        try:
            d["result"] = json.loads(d.pop("result_json", "{}") or "{}")
        except json.JSONDecodeError:
            d["result"] = {}
        return d

    def create_iso_task(self, task_id: str, filename: str, message: str = "Spúšťam import...") -> dict[str, Any]:
        now = utc_now_iso()
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO iso_import_tasks (task_id, filename, status, percent, message, result_json, created_at, updated_at)
                VALUES (?, ?, 'running', 0, ?, '{}', ?, ?)
                """,
                (task_id, filename, message, now, now),
            )
        return self.get_iso_task(task_id)  # type: ignore[return-value]

    def update_iso_task(
        self,
        task_id: str,
        status: str,
        percent: int,
        message: str,
        result: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        now = utc_now_iso()
        with self._conn() as conn:
            if result is not None:
                conn.execute(
                    """
                    UPDATE iso_import_tasks
                    SET status = ?, percent = ?, message = ?, result_json = ?, updated_at = ?
                    WHERE task_id = ?
                    """,
                    (status, max(0, min(100, int(percent))), message, json.dumps(result), now, task_id),
                )
            else:
                conn.execute(
                    """
                    UPDATE iso_import_tasks
                    SET status = ?, percent = ?, message = ?, updated_at = ?
                    WHERE task_id = ?
                    """,
                    (status, max(0, min(100, int(percent))), message, now, task_id),
                )
        return self.get_iso_task(task_id)

    def get_iso_task(self, task_id: str) -> dict[str, Any] | None:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM iso_import_tasks WHERE task_id = ?", (task_id,)).fetchone()
            return self._task_row_to_dict(row) if row else None

    def list_iso_tasks(self, limit: int = 20) -> list[dict[str, Any]]:
        limit = max(1, min(limit, 100))
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM iso_import_tasks ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
            return [self._task_row_to_dict(r) for r in rows]

    # ------------------------------------------------------------------
    # Live / Ninite App Bundles (Phase 4D)
    # ------------------------------------------------------------------

    @staticmethod
    def _live_bundle_row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["create_toolbox_shortcut"] = bool(d["create_toolbox_shortcut"])
        try:
            app_ids = json.loads(d.pop("app_ids_json", "[]") or "[]")
            if not isinstance(app_ids, list):
                app_ids = []
        except json.JSONDecodeError:
            app_ids = []
        d["app_ids"] = [str(x) for x in app_ids]
        try:
            exp_dt = datetime.fromisoformat(str(d["expires_at"]))
            d["is_expired"] = exp_dt <= datetime.now(timezone.utc)
        except ValueError:
            d["is_expired"] = True
        return d

    def create_live_bundle(
        self,
        app_ids: list[str],
        create_toolbox_shortcut: bool = False,
        label: str = "",
        ttl_seconds: int = 7200,
    ) -> dict[str, Any]:
        clean_apps = list(dict.fromkeys(str(x).strip() for x in app_ids if str(x).strip()))
        now = datetime.now(timezone.utc)
        now_iso = now.isoformat(timespec="seconds")
        expires_iso = (now + timedelta(seconds=ttl_seconds)).isoformat(timespec="seconds")
        clean_label = str(label or "").strip()[:80]

        with self._conn() as conn:
            active_rows = conn.execute(
                "SELECT pin FROM live_app_bundles WHERE expires_at > ?",
                (now_iso,),
            ).fetchall()
            active_pins = {str(r["pin"]) for r in active_rows}
            pin = ""
            for _ in range(200):
                candidate = f"{secrets.randbelow(9000) + 1000}"
                if candidate not in active_pins:
                    pin = candidate
                    break
            if not pin:
                raise RuntimeError("No free 4-digit PIN available in active pool")

            cur = conn.execute(
                """
                INSERT INTO live_app_bundles (
                    pin, label, app_ids_json, create_toolbox_shortcut,
                    created_at, expires_at, used_count, last_status,
                    last_hostname, last_client_ip
                ) VALUES (?, ?, ?, ?, ?, ?, 0, 'pending', '', '')
                """,
                (
                    pin,
                    clean_label,
                    json.dumps(clean_apps),
                    1 if create_toolbox_shortcut else 0,
                    now_iso,
                    expires_iso,
                ),
            )
            row = conn.execute(
                "SELECT * FROM live_app_bundles WHERE id = ?",
                (cur.lastrowid,),
            ).fetchone()
            return self._live_bundle_row_to_dict(row)  # type: ignore[arg-type]

    def get_live_bundle_by_pin(self, pin: str) -> dict[str, Any] | None:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM live_app_bundles WHERE pin = ? ORDER BY id DESC LIMIT 1",
                (str(pin).strip(),),
            ).fetchone()
            return self._live_bundle_row_to_dict(row) if row else None

    def list_live_bundles(self, limit: int = 30) -> list[dict[str, Any]]:
        limit = max(1, min(limit, 100))
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM live_app_bundles ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [self._live_bundle_row_to_dict(r) for r in rows]

    def update_live_bundle_status(
        self,
        pin: str,
        status: str,
        hostname: str = "",
        client_ip: str = "",
    ) -> dict[str, Any] | None:
        norm_status = str(status or "").strip().lower()
        if norm_status == "install_complete":
            norm_status = "completed"
        if norm_status not in VALID_LIVE_BUNDLE_STATUSES:
            raise ValueError(f"Invalid live bundle status: {status!r}")

        clean_host = str(hostname or "").strip()[:64]
        clean_ip = str(client_ip or "").strip()[:64]

        with self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM live_app_bundles WHERE pin = ? ORDER BY id DESC LIMIT 1",
                (str(pin).strip(),),
            ).fetchone()
            if row is None:
                return None

            used_count = int(row["used_count"] or 0)
            if norm_status == "running" or (norm_status in ("completed", "failed") and used_count == 0):
                used_count += 1

            conn.execute(
                """
                UPDATE live_app_bundles
                SET last_status = ?,
                    last_hostname = CASE WHEN ? != '' THEN ? ELSE last_hostname END,
                    last_client_ip = CASE WHEN ? != '' THEN ? ELSE last_client_ip END,
                    used_count = ?
                WHERE id = ?
                """,
                (norm_status, clean_host, clean_host, clean_ip, clean_ip, used_count, row["id"]),
            )
            updated = conn.execute(
                "SELECT * FROM live_app_bundles WHERE id = ?",
                (row["id"],),
            ).fetchone()
            return self._live_bundle_row_to_dict(updated)  # type: ignore[arg-type]
