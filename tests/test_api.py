from __future__ import annotations

import json
import sqlite3
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from marel_deploy.app import create_app
from marel_deploy.config import Settings


@pytest.fixture()
def client(tmp_path: Path) -> TestClient:
    repo_root = Path(__file__).resolve().parents[1]
    data_dir = tmp_path / "deploy"
    (data_dir / "winpe").mkdir(parents=True)
    (data_dir / "wim" / "win11-ltsc-2024").mkdir(parents=True)
    (data_dir / "cache" / "apps").mkdir(parents=True)
    (data_dir / "cache" / "odt").mkdir(parents=True)
    (data_dir / "winpe" / "boot.wim").write_bytes(b"fake-wim")
    (data_dir / "winpe" / "wimboot").write_bytes(b"fake-wimboot")
    (data_dir / "wim" / "win11-ltsc-2024" / "install.wim").write_bytes(b"fake-install")
    (data_dir / "cache" / "apps" / "manifest.json").write_text(
        json.dumps(
            {
                "updated_at": "2026-12-09T08:00:00+00:00",
                "apps": {
                    "7zip": {
                        "filename": "7z2409-x64.msi",
                        "sha256": "ec6af1ea0367d16dde6639a89a080a524cebc4d4bedfe00ed0cac4b865a918d8",
                        "size_bytes": 1987584,
                        "installer_type": "msi",
                        "silent_args": "/qn /norestart",
                        "winget_id": "7zip.7zip",
                        "cached": True,
                        "status": "cached",
                    }
                },
                "odt": {"status": "ready", "installer_file": "setup.exe"},
            }
        ),
        encoding="utf-8",
    )

    cfg = Settings(
        server_ip="10.20.30.38",
        port=8085,
        files_url="http://10.20.30.38:8086",
        data_dir=data_dir,
        profiles_dir=repo_root / "config" / "profiles",
        templates_dir=repo_root / "templates",
        apps_catalog_path=repo_root / "config" / "apps_catalog.yaml",
        os_catalog_path=repo_root / "config" / "os_catalog.yaml",
        static_dir=repo_root / "static",
        db_path=tmp_path / "state.db",
        menu_timeout_ms=10000,
        ha_token="",
    )
    app = create_app(cfg)
    return TestClient(app)


def test_health(client: TestClient) -> None:
    resp = client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["default_lan_safe_mode"] is True
    assert "win11-ltsc-2024" in body["profiles"]
    assert body["artifacts"]["winpe_boot_wim"] is True


def test_web_cockpit_and_catalog(client: TestClient) -> None:
    r_ui = client.get("/")
    assert r_ui.status_code == 200
    assert "MAREL Deploy Cockpit" in r_ui.text
    assert "https://cdn" not in r_ui.text
    assert "http://" not in r_ui.text

    r_js = client.get("/static/app.js")
    assert r_js.status_code == 200
    assert "/api/catalog" in r_js.text

    r_cat = client.get("/api/catalog")
    assert r_cat.status_code == 200
    cat = r_cat.json()
    assert "windows" in cat["os"]
    assert "linux" in cat["os"]
    assert "tools" in cat["os"]

    win_ltsc = next(x for x in cat["os"]["windows"] if x["id"] == "win11-ltsc-2024")
    assert win_ltsc["available"] is True
    win_11_pro = next(x for x in cat["os"]["windows"] if x["id"] == "win11-24h2-pro-sk")
    assert win_11_pro["available"] is False

    preset_ids = {p["id"] for p in cat["presets"]}
    assert {"cisty-os", "zaklad", "kancelaria", "servis-pc"}.issubset(preset_ids)

    app_7z = next(a for a in cat["apps"] if a["id"] == "7zip")
    assert app_7z["cached"] is True
    assert app_7z["cache_status"] == "cached"


def test_boot_ipxe_stage1_and_hierarchical_safe_default_localboot(client: TestClient) -> None:
    r1 = client.get("/boot.ipxe")
    assert r1.status_code == 200
    assert "chain --autofree http://10.20.30.38:8085/boot.ipxe?mac=${net0/mac}" in r1.text
    assert "|| exit 1" in r1.text
    assert "exit 0" not in r1.text

    # Unregistered MAC MUST default to localboot with 10s timeout and hierarchical submenus
    r2 = client.get("/boot.ipxe?mac=aa:bb:cc:dd:ee:01&platform=efi&arch=x86_64")
    assert r2.status_code == 200
    assert "choose --timeout 10000 --default localboot selected || goto localboot" in r2.text
    assert "item menu_windows" in r2.text
    assert "item menu_linux" in r2.text
    assert "item menu_tools" in r2.text
    assert ":menu_windows\n" in r2.text
    assert ":menu_linux\n" in r2.text
    assert ":menu_tools\n" in r2.text
    assert ":localboot\necho [marel-deploy] Localboot selected (Default LAN protection). Exiting PXE...\nexit 1\n" in r2.text
    assert "exit 0" not in r2.text
    assert ":confirm_win11-ltsc-2024" in r2.text
    assert "mode=deploy&confirmed=1" in r2.text


def test_stage_safety_gate_blocks_unregistered_destructive_deploy(client: TestClient) -> None:
    mac = "aa:bb:cc:dd:ee:02"
    r_json = client.get(f"/api/winpe/stage/{mac}?mode=deploy")
    assert r_json.status_code == 200
    assert r_json.json()["allow_destructive"] is False
    assert r_json.json()["mode"] == "winpe_test"

    r_cmd = client.get(f"/api/winpe/stage/{mac}.cmd?mode=deploy")
    assert r_cmd.status_code == 200
    assert "Safe winpe_test mode" in r_cmd.text
    assert "/Apply-Image" not in r_cmd.text

    r_dep_block = client.get(f"/api/winpe/deploy/{mac}.cmd")
    assert r_dep_block.status_code == 403
    r_dep_block2 = client.get(f"/api/winpe/deploy/{mac}.cmd?mode=deploy")
    assert r_dep_block2.status_code == 403

    r_conf = client.get(f"/api/winpe/stage/{mac}.cmd?profile=kancelaria&mode=deploy&confirmed=1")
    assert r_conf.status_code == 200
    assert f"/api/winpe/deploy/{mac}.cmd?profile=kancelaria&mode=deploy&confirmed=1" in r_conf.text
    assert "call X:\\deploy.cmd" in r_conf.text
    assert "/Apply-Image" not in r_conf.text

    r_dep_conf = client.get(f"/api/winpe/deploy/{mac}.cmd?profile=kancelaria&mode=deploy&confirmed=1")
    assert r_dep_conf.status_code == 200
    assert "wpeutil UpdateBootInfo" in r_dep_conf.text
    assert "PEFirmwareType > X:\\fw.txt" in r_dep_conf.text
    assert 'findstr /I "0x2" X:\\fw.txt' in r_dep_conf.text
    assert "/Apply-Image" in r_dep_conf.text
    assert "bcdboot.exe" in r_dep_conf.text
    assert "wpeutil reboot" in r_dep_conf.text


def test_queued_deploy_pipeline_and_anti_loop_completion(client: TestClient) -> None:
    mac = "BC:24:11:39:9E:01"
    q = client.post(
        "/api/queue",
        json={"mac": mac, "profile": "win11-ltsc-2024", "hostname": "MAREL-TEST-399", "mode": "deploy"},
    )
    assert q.status_code == 200
    assert q.json()["entry"]["mac"] == "bc:24:11:39:9e:01"

    r = client.get(f"/boot.ipxe?mac={mac}&platform=efi&arch=x86_64")
    assert r.status_code == 200
    assert "kernel http://10.20.30.38:8086/winpe/wimboot gui" in r.text

    sj = client.get(f"/api/winpe/stage/{mac}")
    assert sj.status_code == 200
    assert sj.json()["allow_destructive"] is True

    sc = client.get(f"/api/winpe/stage/{mac}.cmd")
    assert sc.status_code == 200
    assert "curl.exe -fsSL" in sc.text
    assert "/api/winpe/deploy/bc:24:11:39:9e:01.cmd" in sc.text
    assert "call X:\\deploy.cmd" in sc.text
    assert "/Apply-Image" not in sc.text

    dc = client.get(f"/api/winpe/deploy/{mac}.cmd")
    assert dc.status_code == 200
    assert 'set "IPXE_PLATFORM=efi"' in dc.text
    assert 'if /I "%IPXE_PLATFORM%"=="efi"' in dc.text
    assert 'set "FW_MODE=UEFI"' in dc.text
    assert "convert gpt" in dc.text
    assert "create partition efi size=260" in dc.text
    assert "bcdboot.exe W:\\Windows /s S: /f %FW_MODE%" in dc.text
    assert "wpeutil UpdateBootInfo" in dc.text
    assert "PEFirmwareType > X:\\fw.txt" in dc.text
    assert 'findstr /I "0x2" X:\\fw.txt' in dc.text
    assert "diskpart /s X:\\partition.txt" in dc.text
    assert "/ScratchDir:W:\\_marel_tmp\\scratch" in dc.text
    assert "regsvr32.exe /s X:\\Windows\\System32\\actxprxy.dll" in dc.text
    assert "regsvr32.exe /s X:\\Windows\\System32\\Dism\\DismCorePS.dll" in dc.text
    assert "dism.exe /Image:W:\\" in dc.text
    assert "if %ERRORLEVEL% neq 0 goto :fail_step" in dc.text
    assert "/Apply-Image" in dc.text
    assert "offline-drivers.tar" in dc.text
    assert "unattend.xml" in dc.text
    assert "wpeutil reboot" in dc.text

    client.post("/api/webhook/status", json={"mac": mac, "state": "deploy_started"})

    w_img = client.post("/api/webhook/status", json={"mac": mac, "state": "image_applied"})
    assert w_img.status_code == 200
    assert w_img.json()["entry"]["auto_boot"] is False

    dc_after = client.get(f"/api/winpe/deploy/{mac}.cmd")
    assert dc_after.status_code == 403

    r_after_img = client.get(f"/boot.ipxe?mac={mac}")
    assert "--default localboot" in r_after_img.text

    w_done = client.post("/api/webhook/status", json={"mac": mac, "state": "install_complete"})
    assert w_done.status_code == 200
    entry = w_done.json()["entry"]
    assert entry["status"] == "completed"
    assert entry["auto_boot"] is False
    assert "total_duration_seconds" in entry["metadata"]


def test_job_accounts_tpm_bypass_panther_cleanup_and_sqlite_redaction(client: TestClient) -> None:
    mac = "aa:bb:cc:dd:ee:44"
    secret_admin_pw = "TajneHeslo!Admin&123"
    secret_user_pw = "User'Pass<Test>99"

    r_job = client.post(
        "/api/jobs",
        json={
            "mac": mac,
            "os_id": "win11-ltsc-2024",
            "tpm_bypass": True,
            "hostname": "PC-NOVAK-01",
            "accounts": [
                {
                    "username": "AdminIT",
                    "role": "admin",
                    "password": secret_admin_pw,
                    "require_password_change": False,
                },
                {
                    "username": "Jozef",
                    "role": "standard",
                    "password": secret_user_pw,
                    "require_password_change": True,
                },
            ],
            "selected_apps": ["7zip", "ms-office-odt", "rustdesk"],
            "allow_online_winget": False,
            "mode": "deploy",
            "auto_boot": True,
        },
    )
    assert r_job.status_code == 200
    job_resp_text = r_job.text
    assert secret_admin_pw not in job_resp_text
    assert secret_user_pw not in job_resp_text
    assert r_job.json()["entry"]["job_config"]["accounts"][0]["password"] == "***"
    assert r_job.json()["entry"]["job_config"]["accounts"][0]["has_password"] is True

    # GET /api/clients and /api/events must NEVER expose plaintext passwords
    r_clients = client.get("/api/clients")
    assert r_clients.status_code == 200
    assert secret_admin_pw not in r_clients.text
    assert secret_user_pw not in r_clients.text

    r_events = client.get(f"/api/events?mac={mac}")
    assert r_events.status_code == 200
    assert secret_admin_pw not in r_events.text
    assert secret_user_pw not in r_events.text

    # deploy.cmd must include LabConfig TPM/SecureBoot/RAM/CPU bypass keys
    r_dep = client.get(f"/api/winpe/deploy/{mac}.cmd")
    assert r_dep.status_code == 200
    assert "BypassTPMCheck" in r_dep.text
    assert "BypassSecureBootCheck" in r_dep.text
    assert "BypassRAMCheck" in r_dep.text
    assert "BypassCPUCheck" in r_dep.text
    assert "HKLM\\OFFLINE_SYS\\Setup\\LabConfig" in r_dep.text

    # unattend.xml must contain valid escaped XML with hostname and primary admin
    r_xml = client.get(f"/api/unattend/{mac}.xml")
    assert r_xml.status_code == 200
    root = ET.fromstring(r_xml.text)
    assert root.tag.endswith("unattend")
    assert "PC-NOVAK-01" in r_xml.text
    assert "AdminIT" in r_xml.text

    # bootstrap.ps1 must provision both accounts, force pw change, install ODT & clean Panther
    r_ps1 = client.get(f"/api/bootstrap/{mac}.ps1")
    assert r_ps1.status_code == 200
    assert "AdminIT" in r_ps1.text
    assert "Jozef" in r_ps1.text
    assert "User''Pass<Test>99" in r_ps1.text
    assert "/logonpasswordchg:yes" in r_ps1.text
    assert "C:\\Windows\\Panther\\unattend.xml" in r_ps1.text
    assert "C:\\Windows\\Panther\\Unattend\\unattend.xml" in r_ps1.text
    assert "configuration-sk.xml" in r_ps1.text
    assert "rustdesk-config.toml" in r_ps1.text

    # After install_complete, SQLite must irreversibly redact all passwords
    r_done = client.post("/api/webhook/status", json={"mac": mac, "state": "install_complete"})
    assert r_done.status_code == 200
    done_cfg = r_done.json()["entry"]["job_config"]
    assert done_cfg["credentials_redacted"] is True
    assert done_cfg["accounts"][0]["username"] == "AdminIT"
    assert done_cfg["accounts"][0]["role"] == "admin"
    assert done_cfg["accounts"][0]["password"] == "[REDACTED]"
    assert done_cfg["accounts"][1]["username"] == "Jozef"
    assert done_cfg["accounts"][1]["password"] == "[REDACTED]"

    # Verify directly in raw SQLite DB file that no password string remains anywhere
    db_path = client.app.state.settings.db_path  # type: ignore[attr-defined]
    conn = sqlite3.connect(str(db_path))
    raw_rows = conn.execute("SELECT job_config_json FROM deploy_queue WHERE mac = ?", (mac,)).fetchall()
    raw_events = conn.execute("SELECT details_json, message FROM deploy_events WHERE mac = ?", (mac,)).fetchall()
    conn.close()
    raw_blob = json.dumps({"q": raw_rows, "e": raw_events})
    assert secret_admin_pw not in raw_blob
    assert secret_user_pw not in raw_blob


def test_cancel_job_redacts_passwords_and_disables_autoboot(client: TestClient) -> None:
    mac = "aa:bb:cc:dd:ee:55"
    pw = "CancelMeSecret#2026"
    r_put = client.put(
        f"/api/queue/{mac}",
        json={
            "os_id": "win11-ltsc-2024",
            "hostname": "PC-CANCEL-01",
            "accounts": [{"username": "Technik", "role": "admin", "password": pw}],
            "selected_apps": [],
            "mode": "deploy",
            "auto_boot": True,
        },
    )
    assert r_put.status_code == 200
    assert pw not in r_put.text

    r_cancel = client.post(f"/api/jobs/{mac}/cancel")
    assert r_cancel.status_code == 200
    entry = r_cancel.json()["entry"]
    assert entry["status"] == "cancelled"
    assert entry["auto_boot"] is False
    assert entry["job_config"]["credentials_redacted"] is True
    assert entry["job_config"]["accounts"][0]["password"] == "[REDACTED]"

    db_path = client.app.state.settings.db_path  # type: ignore[attr-defined]
    conn = sqlite3.connect(str(db_path))
    raw_cfg = conn.execute("SELECT job_config_json FROM deploy_queue WHERE mac = ?", (mac,)).fetchone()[0]
    conn.close()
    assert pw not in raw_cfg


def test_unattend_xml_and_bootstrap_ps1(client: TestClient) -> None:
    mac = "bc:24:11:39:9e:01"
    rx = client.get(f"/api/unattend/{mac}.xml")
    assert rx.status_code == 200
    root = ET.fromstring(rx.text)
    assert root.tag.endswith("unattend")
    assert "sk-SK" in rx.text
    assert "BypassNRO" in rx.text
    assert f"/api/bootstrap/{mac}.ps1" in rx.text

    rp = client.get(f"/api/bootstrap/{mac}.ps1")
    assert rp.status_code == 200
    assert "Get-FileHash" in rp.text
    assert "SHA256" in rp.text
    assert "install_complete" in rp.text
    assert "Get-PhysicalDisk" in rp.text


def test_ipxe_platform_efi_vs_pcbios_and_unknown_fallback(client: TestClient) -> None:
    mac_bios = "aa:bb:cc:dd:ee:11"
    client.post("/api/queue", json={"mac": mac_bios, "profile": "win11-ltsc-2024", "mode": "deploy"})
    client.get(f"/boot.ipxe?mac={mac_bios}&platform=pcbios&arch=x86_64")
    dc_bios = client.get(f"/api/winpe/deploy/{mac_bios}.cmd")
    assert dc_bios.status_code == 200
    assert 'set "IPXE_PLATFORM=pcbios"' in dc_bios.text

    mac_manual = "aa:bb:cc:dd:ee:22"
    menu_efi = client.get(f"/boot.ipxe?mac={mac_manual}&platform=efi&arch=x86_64")
    assert "mode=deploy&confirmed=1&platform=efi" in menu_efi.text
    stage_manual = client.get(f"/api/winpe/stage/{mac_manual}.cmd?profile=win11-ltsc-2024&mode=deploy&confirmed=1&platform=efi")
    assert f"/api/winpe/deploy/{mac_manual}.cmd?profile=win11-ltsc-2024&mode=deploy&confirmed=1&platform=efi" in stage_manual.text
    dep_manual = client.get(f"/api/winpe/deploy/{mac_manual}.cmd?profile=win11-ltsc-2024&mode=deploy&confirmed=1&platform=efi")
    assert dep_manual.status_code == 200
    assert 'set "IPXE_PLATFORM=efi"' in dep_manual.text

    mac_unk = "aa:bb:cc:dd:ee:33"
    dep_unk = client.get(f"/api/winpe/deploy/{mac_unk}.cmd?profile=win11-ltsc-2024&mode=deploy&confirmed=1")
    assert dep_unk.status_code == 200
    assert 'set "IPXE_PLATFORM="' in dep_unk.text
    assert "PEFirmwareType > X:\\fw.txt" in dep_unk.text


def test_winpe_gui_mode_stage_ipxe_and_events(client: TestClient) -> None:
    mac = "aa:bb:cc:dd:ee:66"

    # /boot.ipxe safe menu includes interactive WinPE GUI while keeping localboot default
    menu = client.get(f"/boot.ipxe?mac={mac}&platform=efi&arch=x86_64")
    assert menu.status_code == 200
    assert "choose --timeout 10000 --default localboot selected || goto localboot" in menu.text
    assert "item winpe_gui" in menu.text
    assert ":winpe_gui\n" in menu.text
    assert f"/api/winpe/stage/{mac}.cmd?mode=winpe_gui&platform=efi startnet.cmd" in menu.text

    # Stage cmd for winpe_gui downloads marel-gui.exe + sha256, checks hash, runs start /WAIT and handles 0/10/20
    st_gui = client.get(f"/api/winpe/stage/{mac}.cmd?mode=winpe_gui&platform=efi")
    assert st_gui.status_code == 200
    assert "http://10.20.30.38:8086/winpe/tools/marel-gui.exe" in st_gui.text
    assert "http://10.20.30.38:8086/winpe/tools/marel-gui.exe.sha256" in st_gui.text
    assert 'start "" /WAIT X:\\marel-gui.exe' in st_gui.text
    assert "--auto-smoke" not in st_gui.text
    assert f"/api/stage/{mac}/deploy.cmd?platform=%DEPLOY_PLAT%" in st_gui.text
    assert "/Apply-Image" not in st_gui.text

    # Smoke mode appends --auto-smoke and disables auto_boot on winpe_gui_ready event
    q_smoke = client.post(
        "/api/queue",
        json={"mac": mac, "profile": "win11-ltsc-2024", "hostname": "SMOKE-GUI", "mode": "winpe_gui_smoke", "auto_boot": True},
    )
    assert q_smoke.status_code == 200
    st_smoke = client.get(f"/api/winpe/stage/{mac}.cmd")
    assert st_smoke.status_code == 200
    assert "--auto-smoke" in st_smoke.text

    # /api/stage/{mac}/deploy.cmd is blocked before a deploy job exists
    dep_before = client.get(f"/api/stage/{mac}/deploy.cmd")
    assert dep_before.status_code == 403

    # /api/events/{mac} records winpe_gui_ready, strips any password key, and clears auto_boot for smoke
    ev = client.post(
        f"/api/events/{mac}",
        json={
            "state": "winpe_gui_ready",
            "message": "Smoke window ready",
            "details": {"screen_width": 1280, "screen_height": 800, "password": "LeakAttempt"},
        },
    )
    assert ev.status_code == 200
    assert ev.json()["entry"]["auto_boot"] is False
    assert "LeakAttempt" not in ev.text

    # Once GUI submits POST /api/jobs, /api/stage/{mac}/deploy.cmd returns 200 with deploy pipeline
    job_res = client.post(
        "/api/jobs",
        json={
            "mac": mac,
            "os_id": "win11-ltsc-2024",
            "hostname": "GUI-CLIENT-01",
            "accounts": [{"username": "Technik", "role": "admin", "password": "OneTimeGuiPass!1"}],
            "selected_apps": ["7zip"],
            "mode": "deploy",
            "auto_boot": True,
        },
    )
    assert job_res.status_code == 200
    dep_after = client.get(f"/api/stage/{mac}/deploy.cmd?platform=efi")
    assert dep_after.status_code == 200
    assert "/Apply-Image" in dep_after.text
    assert 'set "IPXE_PLATFORM=efi"' in dep_after.text

    # Zero-Touch deploy still bypasses GUI completely
    st_zt = client.get(f"/api/winpe/stage/{mac}.cmd?platform=efi")
    assert st_zt.status_code == 200
    assert "marel-gui.exe" not in st_zt.text
    assert "call X:\\deploy.cmd" in st_zt.text


def test_phase3c_multi_edition_wim_esd_and_tpm_bypass(client: TestClient) -> None:
    data_dir: Path = client.app.state.settings.data_dir  # type: ignore[attr-defined]
    (data_dir / "wim" / "win11-sk").mkdir(parents=True, exist_ok=True)
    (data_dir / "wim" / "win10-sk").mkdir(parents=True, exist_ok=True)
    (data_dir / "wim" / "win11-sk" / "install.esd").write_bytes(b"fake-esd")
    (data_dir / "wim" / "win10-sk" / "install.wim").write_bytes(b"fake-win10-wim")
    (data_dir / "os_catalog_manifest.json").write_text(
        json.dumps(
            {
                "updated_at": "2026-12-09T12:00:00+00:00",
                "items": {
                    "win11-24h2-pro-sk": {"available": True, "wim_path": "wim/win11-sk/install.esd", "wim_index": 6},
                    "win11-24h2-home-sk": {"available": True, "wim_path": "wim/win11-sk/install.esd", "wim_index": 1},
                    "win10-22h2-pro-sk": {"available": True, "wim_path": "wim/win10-sk/install.wim", "wim_index": 6},
                    "win10-22h2-home-sk": {"available": True, "wim_path": "wim/win10-sk/install.wim", "wim_index": 1},
                },
            }
        ),
        encoding="utf-8",
    )

    r_cat = client.get("/api/catalog")
    assert r_cat.status_code == 200
    win_list = r_cat.json()["os"]["windows"]
    assert [w["id"] for w in win_list] == [
        "win11-24h2-pro-sk",
        "win11-24h2-home-sk",
        "win11-ltsc-2024",
        "win10-22h2-pro-sk",
        "win10-22h2-home-sk",
        "win10-ltsc-2021",
    ]
    assert next(w for w in win_list if w["id"] == "win10-ltsc-2021")["available"] is False

    # Multi-edition ESD with Pro index 6 + TPM bypass
    mac_pro = "aa:bb:cc:dd:ee:81"
    r_pro = client.post(
        "/api/jobs",
        json={
            "mac": mac_pro,
            "os_id": "win11-24h2-pro-sk",
            "tpm_bypass": True,
            "hostname": "PC-WIN11-PRO",
            "accounts": [{"username": "Technik", "role": "admin", "password": "Pw1"}],
            "mode": "deploy",
        },
    )
    assert r_pro.status_code == 200
    dep_pro = client.get(f"/api/winpe/deploy/{mac_pro}.cmd?platform=efi")
    assert dep_pro.status_code == 200
    assert "wim/win11-sk/install.esd" in dep_pro.text
    assert "/ImageFile:W:\\_marel_tmp\\install.esd /Index:6" in dep_pro.text
    assert "del /f /q W:\\_marel_tmp\\install.esd" in dep_pro.text
    assert "BypassTPMCheck" in dep_pro.text

    # Same ESD with Home index 1 + TPM bypass
    mac_home = "aa:bb:cc:dd:ee:82"
    r_home = client.post(
        "/api/jobs",
        json={
            "mac": mac_home,
            "os_id": "win11-24h2-home-sk",
            "tpm_bypass": True,
            "hostname": "PC-WIN11-HOME",
            "accounts": [{"username": "Technik", "role": "admin", "password": "Pw1"}],
            "mode": "deploy",
        },
    )
    assert r_home.status_code == 200
    dep_home = client.get(f"/api/winpe/deploy/{mac_home}.cmd?platform=efi")
    assert dep_home.status_code == 200
    assert "/ImageFile:W:\\_marel_tmp\\install.esd /Index:1" in dep_home.text
    assert "BypassTPMCheck" in dep_home.text

    # Win10 Pro index 6 on WIM (tpm_bypass disabled for Win10)
    mac_w10 = "aa:bb:cc:dd:ee:83"
    r_w10 = client.post(
        "/api/jobs",
        json={
            "mac": mac_w10,
            "os_id": "win10-22h2-pro-sk",
            "tpm_bypass": True,
            "hostname": "PC-WIN10-PRO",
            "accounts": [{"username": "Technik", "role": "admin", "password": "Pw1"}],
            "mode": "deploy",
        },
    )
    assert r_w10.status_code == 200
    dep_w10 = client.get(f"/api/winpe/deploy/{mac_w10}.cmd?platform=efi")
    assert dep_w10.status_code == 200
    assert "/ImageFile:W:\\_marel_tmp\\install.wim /Index:6" in dep_w10.text
    assert "BypassTPMCheck" not in dep_w10.text

    # Reject non-Windows OS and unavailable Windows OS in /api/jobs
    r_bad_linux = client.post("/api/jobs", json={"mac": "aa:bb:cc:dd:ee:84", "os_id": "debian-12-netinst", "mode": "deploy"})
    assert r_bad_linux.status_code == 400
    r_bad_unavail = client.post("/api/jobs", json={"mac": "aa:bb:cc:dd:ee:85", "os_id": "win10-ltsc-2021", "mode": "deploy"})
    assert r_bad_unavail.status_code == 400


def test_phase3c_dynamic_ipxe_linux_and_tools_submenus(client: TestClient) -> None:
    data_dir: Path = client.app.state.settings.data_dir  # type: ignore[attr-defined]
    sample_files = [
        "linux/linux-mint-cinnamon/vmlinuz",
        "linux/linux-mint-cinnamon/initrd.lz",
        "linux/linux-mint-cinnamon/live.iso",
        "linux/debian-12-netinst/linux",
        "linux/debian-12-netinst/initrd.gz",
        "tools/hirens-bootcd-pe/boot.wim",
        "tools/hirens-bootcd-pe/bcd",
        "tools/hirens-bootcd-pe/bcd_bios",
        "tools/hirens-bootcd-pe/boot.sdi",
        "tools/systemrescue/sysresccd/boot/x86_64/vmlinuz",
        "tools/systemrescue/sysresccd/boot/x86_64/sysresccd.img",
        "tools/systemrescue/sysresccd/x86_64/airootfs.sfs",
        "tools/clonezilla-live/vmlinuz",
        "tools/clonezilla-live/initrd.img",
        "tools/clonezilla-live/filesystem.squashfs",
        "tools/gparted-live/vmlinuz",
        "tools/gparted-live/initrd.img",
        "tools/gparted-live/filesystem.squashfs",
        "tools/shredos-nwipe/shredos",
        "tools/memtest86plus/memtest64.efi",
        "tools/memtest86plus/memtest64.bin",
    ]
    for rel in sample_files:
        p = data_dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"fake-artifact")

    r_cat = client.get("/api/catalog")
    assert r_cat.status_code == 200
    os_cat = r_cat.json()["os"]
    assert [x["id"] for x in os_cat["linux"]] == ["linux-mint-cinnamon", "ubuntu-2404-lts", "debian-12-netinst"]
    assert [x["id"] for x in os_cat["tools"]] == [
        "hirens-bootcd-pe",
        "systemrescue",
        "clonezilla-live",
        "gparted-live",
        "shredos-nwipe",
        "memtest86plus",
    ]
    assert next(x for x in os_cat["linux"] if x["id"] == "linux-mint-cinnamon")["available"] is True
    assert next(x for x in os_cat["linux"] if x["id"] == "ubuntu-2404-lts")["available"] is False
    assert all(x["available"] is True for x in os_cat["tools"])

    r_ipxe = client.get("/boot.ipxe?mac=aa:bb:cc:dd:ee:77&platform=efi&arch=x86_64")
    assert r_ipxe.status_code == 200
    txt = r_ipxe.text
    assert "choose --timeout 10000 --default localboot selected || goto localboot" in txt
    assert "exit 1" in txt
    assert "exit 0" not in txt
    assert ":boot_linux_linux-mint-cinnamon" in txt
    mint_sec = txt.split(":boot_linux_linux-mint-cinnamon")[1].split(":boot_linux_debian-12-netinst")[0]
    assert "initrd=initrd.lz" in mint_sec
    assert "ip=dhcp" in mint_sec
    assert "ignore_uuid" in mint_sec
    assert "url=http://10.20.30.38:8086/linux/linux-mint-cinnamon/live.iso" in mint_sec
    assert "fetch=" not in mint_sec
    assert ":boot_linux_debian-12-netinst" in txt
    assert "http://10.20.30.38:8086/linux/debian-12-netinst/initrd.gz" in txt
    assert ":boot_tool_hirens-bootcd-pe" in txt
    assert "http://10.20.30.38:8086/tools/hirens-bootcd-pe/boot.wim" in txt
    assert ":boot_tool_systemrescue" in txt
    assert "archiso_http_srv=http://10.20.30.38:8086/tools/systemrescue/" in txt
    assert ":boot_tool_clonezilla-live" in txt
    assert "initrd=initrd.img" in txt
    assert " dhcp " in txt
    assert "ip=dhcp" not in txt.split(":boot_tool_clonezilla-live")[1].split(":boot_tool_shredos-nwipe")[0]
    assert "fetch=http://10.20.30.38:8086/tools/clonezilla-live/filesystem.squashfs" in txt
    assert ":boot_tool_gparted-live" in txt
    assert "fetch=http://10.20.30.38:8086/tools/gparted-live/filesystem.squashfs" in txt
    assert ":boot_tool_shredos-nwipe" in txt
    assert ":boot_tool_memtest86plus" in txt
    assert "chain http://10.20.30.38:8086/tools/memtest86plus/memtest64.efi" in txt


def test_phase3d_one_shot_boot_item_mode(client: TestClient) -> None:
    data_dir: Path = client.app.state.settings.data_dir  # type: ignore[attr-defined]
    sample_files = [
        "linux/linux-mint-cinnamon/vmlinuz",
        "linux/linux-mint-cinnamon/initrd.lz",
        "linux/linux-mint-cinnamon/live.iso",
        "tools/gparted-live/vmlinuz",
        "tools/gparted-live/initrd.img",
        "tools/gparted-live/filesystem.squashfs",
        "tools/memtest86plus/memtest64.efi",
        "tools/memtest86plus/memtest64.bin",
    ]
    for rel in sample_files:
        p = data_dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"fake-artifact")

    # 1. Queue one-shot boot_item via POST /api/jobs (gparted-live)
    mac_gp = "aa:bb:cc:dd:ee:91"
    r_job = client.post(
        "/api/jobs",
        json={"mac": mac_gp, "os_id": "gparted-live", "mode": "boot_item", "auto_boot": True},
    )
    assert r_job.status_code == 200
    assert r_job.json()["entry"]["mode"] == "boot_item"
    assert r_job.json()["entry"]["auto_boot"] is True

    # First /boot.ipxe directly renders gparted-live boot script without interactive menu
    r_ipxe_1 = client.get(f"/boot.ipxe?mac={mac_gp}&platform=efi&arch=x86_64")
    assert r_ipxe_1.status_code == 200
    assert "choose --timeout" not in r_ipxe_1.text
    assert "initrd=initrd.img" in r_ipxe_1.text
    assert " dhcp " in r_ipxe_1.text
    assert "ip=dhcp" not in r_ipxe_1.text
    assert "fetch=http://10.20.30.38:8086/tools/gparted-live/filesystem.squashfs" in r_ipxe_1.text
    assert "exit 1" in r_ipxe_1.text

    # Queue entry must now be pxe_served with auto_boot=False
    q_after = client.get("/api/queue").json()["entries"]
    gp_entry = next(e for e in q_after if e["mac"] == mac_gp)
    assert gp_entry["status"] == "pxe_served"
    assert gp_entry["auto_boot"] is False

    # Second /boot.ipxe must revert to standard safe localboot menu (no PXE loop)
    r_ipxe_2 = client.get(f"/boot.ipxe?mac={mac_gp}&platform=efi&arch=x86_64")
    assert r_ipxe_2.status_code == 200
    assert "choose --timeout 10000 --default localboot selected || goto localboot" in r_ipxe_2.text
    assert "exit 1" in r_ipxe_2.text

    # 2. Queue one-shot boot_item via PUT /api/queue/{mac} with boot_item_id (memtest86plus)
    mac_mt = "aa:bb:cc:dd:ee:92"
    r_put = client.put(
        f"/api/queue/{mac_mt}",
        json={"boot_item_id": "memtest86plus", "mode": "boot_item", "auto_boot": True},
    )
    assert r_put.status_code == 200
    assert r_put.json()["entry"]["auto_boot"] is True

    r_mt = client.get(f"/boot.ipxe?mac={mac_mt}&platform=efi&arch=x86_64")
    assert r_mt.status_code == 200
    assert "choose --timeout" not in r_mt.text
    assert "chain http://10.20.30.38:8086/tools/memtest86plus/memtest64.efi" in r_mt.text
    assert "goto fail" in r_mt.text
    assert "exit 1" in r_mt.text

    q_mt = next(e for e in client.get("/api/queue").json()["entries"] if e["mac"] == mac_mt)
    assert q_mt["status"] == "pxe_served"
    assert q_mt["auto_boot"] is False

    # 3. Reject unavailable, unknown, or Windows items in mode=boot_item via HTTP 400
    r_unavail = client.post(
        "/api/jobs",
        json={"mac": "aa:bb:cc:dd:ee:93", "os_id": "ubuntu-2404-lts", "mode": "boot_item"},
    )
    assert r_unavail.status_code == 400

    r_unknown = client.post(
        "/api/jobs",
        json={"mac": "aa:bb:cc:dd:ee:94", "os_id": "nonexistent-tool", "mode": "boot_item"},
    )
    assert r_unknown.status_code == 400

    r_win = client.post(
        "/api/jobs",
        json={"mac": "aa:bb:cc:dd:ee:95", "os_id": "win11-ltsc-2024", "mode": "boot_item"},
    )
    assert r_win.status_code == 400

    # 4. Unregistered MAC retains default localboot menu (exit 1)
    r_unreg = client.get("/boot.ipxe?mac=aa:bb:cc:dd:ee:96&platform=efi&arch=x86_64")
    assert r_unreg.status_code == 200
    assert "choose --timeout 10000 --default localboot selected || goto localboot" in r_unreg.text
    assert "exit 1" in r_unreg.text


def test_resolve_server_ip_dynamic_and_env_override(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import ipaddress
    from types import SimpleNamespace
    from marel_deploy.config import resolve_server_ip

    monkeypatch.delenv("MAREL_SERVER_IP", raising=False)
    monkeypatch.delenv("MAREL_DEPLOY_SERVER_IP", raising=False)

    # 1. Dynamic primary IP fallback (no env, no request)
    detected = resolve_server_ip()
    addr = ipaddress.IPv4Address(detected)
    assert addr.version == 4

    # 2. HTTP Host header IPv4 extraction + loopback ignored
    req_lan = SimpleNamespace(headers={"host": "10.50.60.70:8085"})
    assert resolve_server_ip(request=req_lan) == "10.50.60.70"

    req_loopback = SimpleNamespace(headers={"host": "127.0.0.1:8085"})
    assert resolve_server_ip(request=req_loopback, configured_ip="10.99.0.10") == "10.99.0.10"

    # 3. MAREL_SERVER_IP=10.20.30.40 switches all generated URLs without any 10.20.30.38
    repo_root = Path(__file__).resolve().parents[1]
    data_dir = tmp_path / "deploy_dyn"
    (data_dir / "winpe").mkdir(parents=True)
    (data_dir / "wim" / "win11-ltsc-2024").mkdir(parents=True)
    (data_dir / "winpe" / "boot.wim").write_bytes(b"fake-wim")
    (data_dir / "winpe" / "wimboot").write_bytes(b"fake-wimboot")
    (data_dir / "wim" / "win11-ltsc-2024" / "install.wim").write_bytes(b"fake-install")

    monkeypatch.setenv("MAREL_SERVER_IP", "10.20.30.40")
    cfg = Settings(
        data_dir=data_dir,
        profiles_dir=repo_root / "config" / "profiles",
        templates_dir=repo_root / "templates",
        apps_catalog_path=repo_root / "config" / "apps_catalog.yaml",
        os_catalog_path=repo_root / "config" / "os_catalog.yaml",
        static_dir=repo_root / "static",
        db_path=tmp_path / "dyn_state.db",
        ha_token="",
    )
    dyn_client = TestClient(create_app(cfg))

    r_health = dyn_client.get("/health")
    assert r_health.status_code == 200
    assert r_health.json()["server_ip"] == "10.20.30.40"
    assert r_health.json()["api_base_url"] == "http://10.20.30.40:8085"
    assert r_health.json()["files_url"] == "http://10.20.30.40:8086"

    r_cat = dyn_client.get("/api/catalog")
    assert r_cat.status_code == 200
    assert r_cat.json()["server"]["ip"] == "10.20.30.40"
    assert r_cat.json()["server"]["files_url"] == "http://10.20.30.40:8086"

    mac = "aa:bb:cc:11:22:33"
    endpoints = [
        dyn_client.get("/boot.ipxe"),
        dyn_client.get(f"/boot.ipxe?mac={mac}&platform=efi"),
        dyn_client.get(f"/api/winpe/stage/{mac}.cmd?mode=winpe_gui"),
        dyn_client.get(f"/api/winpe/deploy/{mac}.cmd?mode=deploy&confirmed=1"),
        dyn_client.get(f"/api/unattend/{mac}.xml"),
        dyn_client.get(f"/api/bootstrap/{mac}.ps1"),
    ]
    for resp in endpoints:
        assert resp.status_code == 200
        assert "10.20.30.38" not in resp.text
        assert "10.20.30.40" in resp.text


def test_network_devices_discovery_oui_and_gateway_protection(tmp_path: Path) -> None:
    from marel_deploy.network import NetworkDiscoveryService

    repo_root = Path(__file__).resolve().parents[1]
    data_dir = tmp_path / "deploy_net"
    (data_dir / "cache").mkdir(parents=True)
    (data_dir / "winpe").mkdir(parents=True)
    (data_dir / "wim" / "win11-ltsc-2024").mkdir(parents=True)
    (data_dir / "winpe" / "boot.wim").write_bytes(b"fake")
    (data_dir / "winpe" / "wimboot").write_bytes(b"fake")
    (data_dir / "wim" / "win11-ltsc-2024" / "install.wim").write_bytes(b"fake")

    (data_dir / "cache" / "oui.json").write_text(
        json.dumps({"00:25:90": "Super Micro Computer", "00:14:22": "Dell Inc."}),
        encoding="utf-8",
    )

    cfg = Settings(
        server_ip="10.20.30.38",
        files_url="http://10.20.30.38:8086",
        data_dir=data_dir,
        profiles_dir=repo_root / "config" / "profiles",
        templates_dir=repo_root / "templates",
        apps_catalog_path=repo_root / "config" / "apps_catalog.yaml",
        os_catalog_path=repo_root / "config" / "os_catalog.yaml",
        static_dir=repo_root / "static",
        db_path=tmp_path / "net_state.db",
        ha_token="",
    )
    app = create_app(cfg)
    store = app.state.store
    store.upsert_queue_entry(
        mac="bc:24:11:39:9e:01",
        profile="win11-ltsc-2024",
        hostname="MAREL-TEST-399",
        mode="winpe_test",
        auto_boot=False,
    )

    call_counts = {"arp": 0}

    def fake_infra() -> dict[str, object]:
        return {
            "gateway_ip": "10.20.30.1",
            "server_ips": {"10.20.30.38"},
            "server_macs": {"BC:24:11:38:DE:01"},
        }

    def fake_arp() -> dict[str, dict[str, object]]:
        call_counts["arp"] += 1
        return {
            "78:45:58:EB:A9:73": {"mac": "78:45:58:EB:A9:73", "ip": "10.20.30.1", "online": True, "arp_state": "REACHABLE"},
            "00:25:90:AA:BB:CC": {"mac": "00:25:90:AA:BB:CC", "ip": "10.20.30.145", "online": True, "arp_state": "REACHABLE"},
            "BC:24:11:39:9E:01": {"mac": "BC:24:11:39:9E:01", "ip": "10.20.30.226", "online": False, "arp_state": "STALE"},
        }

    def fake_pxe() -> dict[str, dict[str, object]]:
        return {
            "18:66:DA:11:22:33": {
                "mac": "18:66:DA:11:22:33",
                "ip": "",
                "hostname": "PXE-NO-OS",
                "platform": "efi",
                "last_seen": "2026-12-09T14:20:00+00:00",
            }
        }

    def fake_ptr(ips: list[str]) -> dict[str, str]:
        return {"10.20.30.145": "ucet-dell"} if "10.20.30.145" in ips else {}

    app.state.discovery = NetworkDiscoveryService(
        store=store,
        data_dir=data_dir,
        cache_ttl_seconds=12.0,
        infra_reader=fake_infra,
        arp_reader=fake_arp,
        pxe_reader=fake_pxe,
        ptr_resolver=fake_ptr,
    )

    test_client = TestClient(app)
    r1 = test_client.get("/api/network-devices")
    assert r1.status_code == 200
    d1 = r1.json()
    assert d1["cached"] is False
    assert d1["gateway_ip"] == "10.20.30.1"
    assert d1["oui_loaded"] >= 50
    by_mac = {item["mac"]: item for item in d1["devices"]}

    gw = by_mac["78:45:58:EB:A9:73"]
    assert gw["is_infrastructure"] is True
    assert gw["vendor"] == "Ubiquiti"

    srv = by_mac["BC:24:11:38:DE:01"]
    assert srv["is_infrastructure"] is True
    assert srv["vendor"] == "Proxmox / QEMU"

    sm = by_mac["00:25:90:AA:BB:CC"]
    assert sm["is_infrastructure"] is False
    assert sm["vendor"] == "Super Micro Computer"
    assert sm["hostname"] == "ucet-dell"
    assert sm["online"] is True
    assert sm["source"] == "arp"

    pxe_dev = by_mac["18:66:DA:11:22:33"]
    assert pxe_dev["is_infrastructure"] is False
    assert pxe_dev["source"] == "pxe"
    assert pxe_dev["platform"] == "efi"
    assert pxe_dev["vendor"] == "Dell"

    vm399 = by_mac["BC:24:11:39:9E:01"]
    assert vm399["hostname"] == "MAREL-TEST-399"
    assert vm399["queue_mode"] == "winpe_test"

    # Second call uses in-memory cache; ?refresh=1 bypasses cache
    r2 = test_client.get("/api/network-devices")
    assert r2.json()["cached"] is True
    assert call_counts["arp"] == 1

    r3 = test_client.get("/api/network-devices?refresh=1")
    assert r3.json()["cached"] is False
    assert call_counts["arp"] == 2


def test_boot_item_full_flow_and_ui_assets(client: TestClient) -> None:
    data_dir: Path = client.app.state.settings.data_dir  # type: ignore[attr-defined]
    for rel in (
        "linux/debian-12-netinst/linux",
        "linux/debian-12-netinst/initrd.gz",
    ):
        p = data_dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"fake-debian")

    r_ui = client.get("/")
    assert r_ui.status_code == 200
    assert "deviceSearchInput" in r_ui.text
    assert "refreshNetworkBtn" in r_ui.text
    assert "http://" not in r_ui.text

    r_js = client.get("/static/app.js")
    assert r_js.status_code == 200
    assert "/api/network-devices" in r_js.text
    assert 'mode: "boot_item"' in r_js.text
    assert "is_infrastructure" in r_js.text

    mac = "aa:bb:cc:dd:ee:77"
    r_job = client.post(
        "/api/jobs",
        json={"mac": mac, "os_id": "debian-12-netinst", "boot_item_id": "debian-12-netinst", "mode": "boot_item", "auto_boot": True},
    )
    assert r_job.status_code == 200
    assert r_job.json()["entry"]["mode"] == "boot_item"

    r_boot = client.get(f"/boot.ipxe?mac={mac}&platform=efi")
    assert r_boot.status_code == 200
    assert "Debian 12 Netinst" in r_boot.text
    assert "exit 1" in r_boot.text


def test_phase4b_sqlite_catalog_seed_and_crud(client: TestClient) -> None:
    import hashlib

    db_path: Path = client.app.state.settings.db_path  # type: ignore[attr-defined]
    data_dir: Path = client.app.state.settings.data_dir  # type: ignore[attr-defined]

    # Verify SQLite tables were seeded from YAML/manifest
    with sqlite3.connect(str(db_path)) as conn:
        os_cnt = conn.execute("SELECT COUNT(*) FROM os_catalog_items").fetchone()[0]
        app_cnt = conn.execute("SELECT COUNT(*) FROM app_catalog_items").fetchone()[0]
        preset_cnt = conn.execute("SELECT COUNT(*) FROM app_presets").fetchone()[0]
    assert os_cnt >= 13
    assert app_cnt >= 21
    assert preset_cnt >= 4

    # Backward-compatible GET /api/catalog structure for marel-gui.exe
    r_cat = client.get("/api/catalog")
    assert r_cat.status_code == 200
    cat = r_cat.json()
    assert set(["os", "categories", "presets", "apps", "cache", "profiles", "server"]).issubset(cat.keys())
    assert len(cat["os"]["windows"]) >= 6

    # Shared WIM protection on DELETE /api/catalog/os/{id}
    shared_wim = data_dir / "wim" / "win11-sk" / "install.wim"
    shared_wim.parent.mkdir(parents=True, exist_ok=True)
    shared_wim.write_bytes(b"shared-win11-wim")

    # Reorder & PATCH OS item
    r_patch = client.patch(
        "/api/catalog/os/win11-24h2-home-sk",
        json={"name": "Win 11 Home Upravené", "notes": "Test poznámka", "enabled": False, "wim_index": 2},
    )
    assert r_patch.status_code == 200
    assert r_patch.json()["item"]["enabled"] is False
    assert r_patch.json()["item"]["wim_index"] == 2

    # Hidden item excluded from default GET /api/catalog, visible with ?include_disabled=1
    ids_default = {x["id"] for x in client.get("/api/catalog").json()["os"]["windows"]}
    assert "win11-24h2-home-sk" not in ids_default
    ids_admin = {x["id"] for x in client.get("/api/catalog?include_disabled=1").json()["os"]["windows"]}
    assert "win11-24h2-home-sk" in ids_admin

    r_reord = client.post("/api/catalog/os/reorder", json={"ids": ["win11-ltsc-2024", "win11-24h2-pro-sk"]})
    assert r_reord.status_code == 200
    assert r_reord.json()["updated"] == 2

    # Delete Pro while Home still references wim/win11-sk/install.wim -> file MUST NOT be deleted
    r_del1 = client.delete("/api/catalog/os/win11-24h2-pro-sk?delete_files=true")
    assert r_del1.status_code == 200
    assert "wim/win11-sk/install.wim" in r_del1.json()["skipped_shared_files"]
    assert shared_wim.is_file()

    # Delete Home (last reference to wim/win11-sk/install.wim) -> file MUST be deleted
    r_del2 = client.delete("/api/catalog/os/win11-24h2-home-sk?delete_files=true")
    assert r_del2.status_code == 200
    assert "wim/win11-sk/install.wim" in r_del2.json()["deleted_files"]
    assert not shared_wim.exists()

    # App CRUD: multipart upload .msi + SHA-256 + manifest.json sync
    msi_payload = b"MZ-FAKE-MSI-INSTALLER-DATA-4B"
    expected_sha = hashlib.sha256(msi_payload).hexdigest()
    r_app = client.post(
        "/api/catalog/apps",
        data={
            "id": "custom-vpn",
            "name": "Custom VPN Client",
            "category": "service_runtime",
            "silent_args": "/qn /norestart",
        },
        files={"file": ("custom-vpn-1.0.msi", msi_payload, "application/octet-stream")},
    )
    assert r_app.status_code == 200
    app_data = r_app.json()["app"]
    assert app_data["id"] == "custom-vpn"
    assert app_data["sha256"] == expected_sha
    assert (data_dir / "cache" / "apps" / "custom-vpn-1.0.msi").is_file()

    manifest = json.loads((data_dir / "cache" / "apps" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["apps"]["custom-vpn"]["sha256"] == expected_sha
    assert manifest["apps"]["custom-vpn"]["cached"] is True

    # Winget-only app
    r_wg = client.post(
        "/api/catalog/apps",
        json={"id": "wg-tool", "name": "WG Tool", "install_source": "winget", "winget_id": "Vendor.Tool"},
    )
    assert r_wg.status_code == 200
    assert client.patch("/api/catalog/apps/wg-tool", json={"enabled": False}).status_code == 200

    # Presets CRUD
    r_pre = client.post(
        "/api/catalog/presets",
        json={"id": "custom-preset", "name": "Test Balík", "description": "Popis", "apps": ["7zip", "custom-vpn"]},
    )
    assert r_pre.status_code == 200
    assert client.patch("/api/catalog/presets/custom-preset", json={"apps": ["custom-vpn"]}).status_code == 200

    # Delete custom-vpn with delete_file=true -> also removes from preset and disk
    r_del_app = client.delete("/api/catalog/apps/custom-vpn?delete_file=true")
    assert r_del_app.status_code == 200
    assert r_del_app.json()["deleted_file"] == "custom-vpn-1.0.msi"
    assert not (data_dir / "cache" / "apps" / "custom-vpn-1.0.msi").exists()
    assert client.delete("/api/catalog/presets/custom-preset").status_code == 200

    # RustDesk config CRUD
    r_rd0 = client.get("/api/catalog/rustdesk-config")
    assert r_rd0.status_code == 200
    assert r_rd0.json()["exists"] is False

    r_rd_up = client.post(
        "/api/catalog/rustdesk-config",
        files={"file": ("rustdesk-config.toml", b"rendezvous_server = '10.20.30.50'\n", "text/plain")},
    )
    assert r_rd_up.status_code == 200
    assert client.get("/api/catalog/rustdesk-config").json()["exists"] is True
    assert client.delete("/api/catalog/rustdesk-config").json()["deleted"] is True


def test_phase4b_chunked_iso_upload_and_path_traversal(client: TestClient) -> None:
    data_dir: Path = client.app.state.settings.data_dir  # type: ignore[attr-defined]

    # Path traversal MUST be rejected with HTTP 400
    for bad_name in ("../evil.iso", "/etc/passwd", "sub/test.iso", "not-iso.txt"):
        r_bad = client.post(
            "/api/iso/upload/init",
            json={"filename": bad_name, "total_size": 100, "total_chunks": 1},
        )
        assert r_bad.status_code == 400
    assert client.delete("/api/iso/dropzone/..%2Fevil.iso").status_code in (400, 404)

    # Valid 2-chunk ISO upload
    chunk0 = b"A" * 64
    chunk1 = b"B" * 36
    r_init = client.post(
        "/api/iso/upload/init",
        json={"filename": "Test-Image_4B.iso", "total_size": 100, "total_chunks": 2},
    )
    assert r_init.status_code == 200
    uid = r_init.json()["upload_id"]

    assert client.post(f"/api/iso/upload/{uid}/chunk?index=0", content=chunk0).status_code == 200
    assert client.post(f"/api/iso/upload/{uid}/chunk?index=1", content=chunk1).status_code == 200
    r_comp = client.post(f"/api/iso/upload/{uid}/complete")
    assert r_comp.status_code == 200
    assert r_comp.json()["size_bytes"] == 100

    assembled = data_dir / "dropzone" / "Test-Image_4B.iso"
    assert assembled.is_file()
    assert assembled.read_bytes() == chunk0 + chunk1
    assert not (data_dir / ".incoming" / uid).exists()

    r_dz = client.get("/api/iso/dropzone")
    assert r_dz.status_code == 200
    assert any(f["filename"] == "Test-Image_4B.iso" for f in r_dz.json()["files"])


def test_phase4b_iso_inspector_and_import_windows_and_linux(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    import subprocess
    import time

    data_dir: Path = client.app.state.settings.data_dir  # type: ignore[attr-defined]
    dropzone = data_dir / "dropzone"
    dropzone.mkdir(parents=True, exist_ok=True)

    win_iso = dropzone / "Win11_Custom_24H2.iso"
    win_iso.write_bytes(b"FAKE-WINDOWS-ISO-BYTES")
    lin_iso = dropzone / "Debian_Live_Test.iso"
    lin_iso.write_bytes(b"FAKE-LINUX-LIVE-ISO-BYTES")

    def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        exe = cmd[0]
        if exe == "7z" and cmd[1] == "l":
            iso_arg = cmd[-1]
            if "Win11_Custom_24H2.iso" in iso_arg:
                stdout = (
                    "----------\n"
                    "Path = sources/boot.wim\nAttributes = A\nSize = 100\n\n"
                    "Path = sources/install.wim\nAttributes = A\nSize = 200\n"
                )
            else:
                stdout = (
                    "----------\n"
                    "Path = live/vmlinuz\nAttributes = A\nSize = 50\n\n"
                    "Path = live/initrd.img\nAttributes = A\nSize = 60\n\n"
                    "Path = live/filesystem.squashfs\nAttributes = A\nSize = 300\n"
                )
            return subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr="")

        if exe == "7z" and cmd[1] == "e":
            out_flag = next(a for a in cmd if a.startswith("-o"))
            out_dir = Path(out_flag[2:])
            out_dir.mkdir(parents=True, exist_ok=True)
            member = cmd[-1]
            (out_dir / Path(member).name).write_bytes(f"EXTRACTED:{member}".encode("utf-8"))
            return subprocess.CompletedProcess(cmd, 0, stdout="Everything is Ok\n", stderr="")

        if exe == "wimlib-imagex" and cmd[1] == "info":
            stdout = (
                "Index:                  1\n"
                "Name:                   Windows 11 Home Custom\n"
                "Architecture:           x86_64\n"
                "Total Bytes:            4000000000\n\n"
                "Index:                  2\n"
                "Name:                   Windows 11 Pro Custom\n"
                "Architecture:           x86_64\n"
                "Total Bytes:            4200000000\n"
            )
            return subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr="")

        raise AssertionError(f"Unexpected subprocess command in test: {cmd}")

    monkeypatch.setattr(subprocess, "run", fake_run)

    # 1. Inspect & Import Windows multi-edition ISO (with delete_source_iso=True)
    r_win_insp = client.post("/api/iso/inspect", json={"filename": "Win11_Custom_24H2.iso"})
    assert r_win_insp.status_code == 200
    win_info = r_win_insp.json()
    assert win_info["detected_type"] == "windows_iso"
    assert len(win_info["editions"]) == 2

    r_win_imp = client.post(
        "/api/iso/import",
        json={
            "filename": "Win11_Custom_24H2.iso",
            "group_slug": "win11-custom",
            "editions": [
                {"wim_index": 1, "id": "win11-custom-home", "name": "Win 11 Custom Home", "supports_tpm_bypass": True},
                {"wim_index": 2, "id": "win11-custom-pro", "name": "Win 11 Custom Pro", "supports_tpm_bypass": True},
            ],
            "delete_source_iso": True,
        },
    )
    assert r_win_imp.status_code == 200
    win_task_id = r_win_imp.json()["task_id"]

    for _ in range(30):
        t_win = client.get(f"/api/iso/tasks/{win_task_id}").json()
        if t_win["status"] in ("done", "error"):
            break
        time.sleep(0.05)
    assert t_win["status"] == "done"
    assert not win_iso.exists()
    assert (data_dir / "wim" / "win11-custom" / "install.wim").is_file()

    # 2. Inspect & Import Linux Live ISO
    r_lin_insp = client.post("/api/iso/inspect", json={"filename": "Debian_Live_Test.iso"})
    assert r_lin_insp.status_code == 200
    lin_info = r_lin_insp.json()
    assert lin_info["detected_type"] == "linux_tool_iso"
    assert lin_info["boot_type"] == "debian_live_fetch"

    r_lin_imp = client.post(
        "/api/iso/import",
        json={
            "filename": "Debian_Live_Test.iso",
            "category": "linux",
            "slug": "debian-live-custom",
            "name": "Debian Live Custom",
            "delete_source_iso": True,
        },
    )
    assert r_lin_imp.status_code == 200
    lin_task_id = r_lin_imp.json()["task_id"]

    for _ in range(30):
        t_lin = client.get(f"/api/iso/tasks/{lin_task_id}").json()
        if t_lin["status"] in ("done", "error"):
            break
        time.sleep(0.05)
    assert t_lin["status"] == "done"
    assert not lin_iso.exists()
    assert (data_dir / "linux" / "debian-live-custom" / "filesystem.squashfs").is_file()

    # Verify both appear in /api/catalog and /boot.ipxe
    cat = client.get("/api/catalog").json()
    assert any(w["id"] == "win11-custom-pro" and w["available"] and w["wim_index"] == 2 for w in cat["os"]["windows"])
    assert any(lx["id"] == "debian-live-custom" and lx["available"] for lx in cat["os"]["linux"])
    boot_menu = client.get("/boot.ipxe?mac=aa:bb:cc:dd:ee:01").text
    assert "confirm_win11-custom-pro" in boot_menu
    assert "boot_linux_debian-live-custom" in boot_menu


def test_phase4b_install_script_syntax_and_dry_run() -> None:
    import subprocess

    repo_root = Path(__file__).resolve().parents[1]
    script = repo_root / "scripts" / "install.sh"
    assert script.is_file()

    p_syntax = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True, check=False)
    assert p_syntax.returncode == 0, p_syntax.stderr

    p_dry = subprocess.run(
        ["bash", str(script), "--data-dir", "/tmp/marel-dry", "--dry-run"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert p_dry.returncode == 0, p_dry.stderr
    assert "DRY-RUN" in p_dry.stdout
    assert "/tmp/marel-dry" in p_dry.stdout


def test_phase4c_winget_catalog_37_apps_and_idempotent_migration(client: TestClient, tmp_path: Path) -> None:
    from marel_deploy.catalog import seed_catalog_if_empty
    from marel_deploy.db import PHASE4C_WINGET_APPS, StateStore

    r_cat = client.get("/api/catalog")
    assert r_cat.status_code == 200
    cat = r_cat.json()

    apps = cat["apps"]
    assert len(apps) == 37
    winget_apps = [a for a in apps if a["install_source"] == "winget"]
    non_winget_apps = [a for a in apps if a["install_source"] != "winget"]
    assert len(winget_apps) == 16
    assert len(non_winget_apps) == 21

    cat_ids = {c["id"] for c in cat["categories"]}
    assert {"browsers", "office", "media_utils", "remote", "security", "graphics_media", "dev_admin", "service_runtime"}.issubset(cat_ids)

    by_id = {a["id"]: a for a in apps}
    expected_new = {
        "cpu-z": ("CPUID.CPU-Z", "service_runtime"),
        "gpu-z": ("TechPowerUp.GPU-Z", "service_runtime"),
        "rufus": ("Rufus.Rufus", "service_runtime"),
        "powertoys": ("Microsoft.PowerToys", "service_runtime"),
        "teracopy": ("CodeSector.TeraCopy", "service_runtime"),
        "putty": ("PuTTY.PuTTY", "remote"),
        "winscp": ("WinSCP.WinSCP", "remote"),
        "wireguard": ("WireGuard.WireGuard", "remote"),
        "bitwarden": ("Bitwarden.Bitwarden", "security"),
        "gimp": ("GIMP.GIMP", "graphics_media"),
        "paintdotnet": ("dotPDNLLC.paintdotnet", "graphics_media"),
        "obs-studio": ("OBSProject.OBSStudio", "graphics_media"),
        "vscode": ("Microsoft.VisualStudioCode", "dev_admin"),
        "git": ("Git.Git", "dev_admin"),
    }
    for app_id, (wg_id, cat_id) in expected_new.items():
        assert app_id in by_id
        assert by_id[app_id]["winget_id"] == wg_id
        assert by_id[app_id]["category"] == cat_id
        assert by_id[app_id]["install_source"] == "winget"
        assert by_id[app_id]["enabled"] is True
        assert by_id[app_id]["is_builtin"] is True

    # Simulate pre-Phase-4C existing SQLite DB with 23 apps and customized 7zip name
    db_legacy = tmp_path / "legacy_4b.db"
    store = StateStore(db_legacy)
    new_ids = {x["id"] for x in PHASE4C_WINGET_APPS}
    for item in client.app.state.store.list_app_catalog_items(include_disabled=True):  # type: ignore[attr-defined]
        if item["id"] not in new_ids:
            copy_item = dict(item)
            if copy_item["id"] == "7zip":
                copy_item["name"] = "7-Zip Custom Name"
            store.upsert_app_catalog_item(copy_item)
    assert store.count_app_catalog_items() == 23

    cfg = client.app.state.settings  # type: ignore[attr-defined]
    profiles = {"win11-ltsc-2024": {"id": "win11-ltsc-2024"}}
    seeded1 = seed_catalog_if_empty(store, cfg, profiles)
    assert seeded1["apps"] == 14
    assert store.count_app_catalog_items() == 37
    assert store.get_app_catalog_item("7zip")["name"] == "7-Zip Custom Name"  # type: ignore[index]

    # Idempotency check on repeated startup
    seeded2 = seed_catalog_if_empty(store, cfg, profiles)
    assert seeded2["apps"] == 0
    assert store.count_app_catalog_items() == 37


def test_phase4c_teamviewer_host_crud_masking_and_bootstrap(client: TestClient) -> None:
    import hashlib
    import stat

    data_dir: Path = client.app.state.settings.data_dir  # type: ignore[attr-defined]

    # Initial status: unconfigured & no MSI
    r_init = client.get("/api/catalog/teamviewer-host")
    assert r_init.status_code == 200
    d_init = r_init.json()
    assert d_init["configured"] is False
    assert d_init["msi_present"] is False
    assert d_init["custom_config_id_masked"] == ""
    assert d_init["assignment_id_masked"] == ""

    # Web Cockpit contains TeamViewer Host panel & no http://
    r_ui = client.get("/")
    assert r_ui.status_code == 200
    assert "tvHostForm" in r_ui.text
    assert "TeamViewer Host" in r_ui.text
    assert "http://" not in r_ui.text
    r_js = client.get("/static/app.js")
    assert "/api/catalog/teamviewer-host" in r_js.text

    # Save configuration + MSI via multipart upload
    secret_custom = "cfg987654xyz"
    secret_assign = "asn123456qwe"
    msi_bytes = b"FAKE-TEAMVIEWER-HOST-MSI-PAYLOAD-4C"
    expected_sha = hashlib.sha256(msi_bytes).hexdigest()

    r_post = client.post(
        "/api/catalog/teamviewer-host",
        data={
            "custom_config_id": secret_custom,
            "assignment_id": secret_assign,
            "device_alias_template": "%COMPUTERNAME%",
        },
        files={"file": ("TeamViewer_Host_v15.msi", msi_bytes, "application/octet-stream")},
    )
    assert r_post.status_code == 200
    post_data = r_post.json()
    assert post_data["ok"] is True
    assert post_data["configured"] is True
    assert post_data["msi_present"] is True
    assert post_data["msi_filename"] == "TeamViewer_Host.msi"
    assert post_data["msi_sha256"] == expected_sha
    assert post_data["custom_config_id_masked"] == "cfg***xyz"
    assert post_data["assignment_id_masked"] == "asn***qwe"
    assert secret_custom not in r_post.text
    assert secret_assign not in r_post.text

    # Verify GET masking & file permissions (chmod 600 on JSON)
    r_get = client.get("/api/catalog/teamviewer-host")
    assert r_get.status_code == 200
    assert secret_custom not in r_get.text
    assert secret_assign not in r_get.text
    assert r_get.json()["custom_config_id_masked"] == "cfg***xyz"

    cfg_path = data_dir / "cache" / "apps" / "teamviewer-host.json"
    msi_path = data_dir / "cache" / "apps" / "TeamViewer_Host.msi"
    assert cfg_path.is_file()
    assert msi_path.is_file()
    assert stat.S_IMODE(cfg_path.stat().st_mode) == 0o600
    assert stat.S_IMODE(msi_path.stat().st_mode) == 0o644

    # Verify teamviewer-host item is auto-registered in /api/catalog & manifest.json
    cat = client.get("/api/catalog").json()
    tv_item = next((a for a in cat["apps"] if a["id"] == "teamviewer-host"), None)
    assert tv_item is not None
    assert tv_item["cached"] is True
    assert tv_item["sha256"] == expected_sha
    manifest = json.loads((data_dir / "cache" / "apps" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["apps"]["teamviewer-host"]["sha256"] == expected_sha

    # Bootstrap WITHOUT teamviewer-host selected MUST NOT include secret IDs
    mac_no_tv = "aa:bb:cc:dd:ee:91"
    client.post(
        "/api/jobs",
        json={
            "mac": mac_no_tv,
            "os_id": "win11-ltsc-2024",
            "hostname": "NO-TV-PC",
            "accounts": [{"username": "AdminUser", "role": "admin", "password": ""}],
            "selected_apps": ["7zip"],
            "mode": "deploy",
        },
    )
    ps1_no_tv = client.get(f"/api/bootstrap/{mac_no_tv}.ps1").text
    assert secret_custom not in ps1_no_tv
    assert secret_assign not in ps1_no_tv

    # Bootstrap WITH teamviewer-host selected MUST install MSI + wait 15s + run assignment
    mac_with_tv = "aa:bb:cc:dd:ee:92"
    r_job = client.post(
        "/api/jobs",
        json={
            "mac": mac_with_tv,
            "os_id": "win11-ltsc-2024",
            "hostname": "TV-CLIENT-01",
            "accounts": [{"username": "AdminUser", "role": "admin", "password": ""}],
            "selected_apps": ["7zip", "teamviewer-host"],
            "mode": "deploy",
        },
    )
    assert r_job.status_code == 200
    ps1_tv = client.get(f"/api/bootstrap/{mac_with_tv}.ps1").text
    assert "TeamViewer_Host.msi" in ps1_tv
    assert expected_sha in ps1_tv
    assert f"CUSTOMCONFIGID=$tvCustomId" in ps1_tv
    assert secret_custom in ps1_tv
    assert "Start-Sleep -Seconds 15" in ps1_tv
    assert r'C:\Program Files\TeamViewer\TeamViewer.exe' in ps1_tv
    assert f"assignment --id $tvAssignId --device-alias=" in ps1_tv
    assert secret_assign in ps1_tv

    # Delete config + MSI -> restores 37 catalog items
    r_del = client.delete("/api/catalog/teamviewer-host?delete_msi=true")
    assert r_del.status_code == 200
    assert r_del.json() == {"ok": True, "deleted_config": True, "deleted_msi": True}
    assert not cfg_path.exists()
    assert not msi_path.exists()
    assert len(client.get("/api/catalog").json()["apps"]) == 37


def test_phase4d_toolbox_api_path_traversal_and_desktop_shortcut(client: TestClient) -> None:
    import hashlib
    import stat

    data_dir: Path = client.app.state.settings.data_dir  # type: ignore[attr-defined]

    # Empty initial toolbox
    r_init = client.get("/api/toolbox")
    assert r_init.status_code == 200
    init_data = r_init.json()
    assert init_data["count"] == 0
    assert init_data["files"] == []
    assert init_data["toolbox_url"].endswith(":8086/toolbox/")

    # Path traversal & dotfile rejection on upload
    for bad_name in ("../evil.txt", "sub/evil.txt", r"a\b.exe", ".hidden"):
        r_bad = client.post(
            "/api/toolbox/upload",
            files={"file": (bad_name, b"bad-payload", "application/octet-stream")},
        )
        assert r_bad.status_code == 400, f"Expected 400 for {bad_name}, got {r_bad.status_code}"

    # Valid upload (portable tool)
    payload = b"MAREL-PORTABLE-TOOL-BINARY-DATA-4D"
    expected_sha = hashlib.sha256(payload).hexdigest()
    r_up = client.post(
        "/api/toolbox/upload",
        files={"file": ("CrystalDiskInfo64.exe", payload, "application/octet-stream")},
    )
    assert r_up.status_code == 200
    up_data = r_up.json()
    assert up_data["ok"] is True
    assert up_data["name"] == "CrystalDiskInfo64.exe"
    assert up_data["size_bytes"] == len(payload)
    assert up_data["sha256"] == expected_sha
    assert up_data["url"].endswith(":8086/toolbox/CrystalDiskInfo64.exe")

    stored_file = data_dir / "toolbox" / "CrystalDiskInfo64.exe"
    assert stored_file.is_file()
    assert stat.S_IMODE(stored_file.stat().st_mode) == 0o644

    # List reflects uploaded file
    r_list = client.get("/api/toolbox")
    assert r_list.status_code == 200
    assert r_list.json()["count"] == 1
    assert r_list.json()["files"][0]["name"] == "CrystalDiskInfo64.exe"

    # Path traversal & missing checks on DELETE
    assert client.delete("/api/toolbox/sub/evil.txt").status_code == 400
    assert client.delete("/api/toolbox/..%2Fevil.txt").status_code == 400
    assert client.delete("/api/toolbox/nonexistent.exe").status_code == 404

    r_del = client.delete("/api/toolbox/CrystalDiskInfo64.exe")
    assert r_del.status_code == 200
    assert r_del.json() == {"ok": True, "name": "CrystalDiskInfo64.exe", "deleted": True}
    assert not stored_file.exists()

    # Desktop shortcut in bootstrap.ps1 (when create_toolbox_shortcut=True vs False)
    mac_with = "aa:bb:cc:dd:ee:71"
    mac_without = "aa:bb:cc:dd:ee:72"
    for target_mac, flag in ((mac_with, True), (mac_without, False)):
        r_job = client.post(
            "/api/jobs",
            json={
                "mac": target_mac,
                "os_id": "win11-ltsc-2024",
                "hostname": "TB-TEST-PC",
                "accounts": [{"username": "AdminUser", "role": "admin", "password": ""}],
                "selected_apps": ["7zip"],
                "create_toolbox_shortcut": flag,
                "mode": "deploy",
            },
        )
        assert r_job.status_code == 200

    ps1_with = client.get(f"/api/bootstrap/{mac_with}.ps1").text
    assert "MAREL Servisny disk.url" in ps1_with
    assert "[InternetShortcut]" in ps1_with
    assert "URL=http://10.20.30.38:8086/toolbox/" in ps1_with
    assert "IconIndex=13" in ps1_with
    assert "SHELL32.dll" in ps1_with

    ps1_without = client.get(f"/api/bootstrap/{mac_without}.ps1").text
    assert "MAREL Servisny disk.url" not in ps1_without


def test_phase4d_live_ninite_bundle_flow_and_expiration(client: TestClient) -> None:
    from datetime import datetime, timedelta, timezone

    data_dir: Path = client.app.state.settings.data_dir  # type: ignore[attr-defined]
    db_path: Path = client.app.state.settings.db_path  # type: ignore[attr-defined]

    # Configure RustDesk + Paid TeamViewer Host
    r_rd = client.post(
        "/api/catalog/rustdesk-config",
        json={"content": "rendezvous_server = '10.20.30.50:21116'\n"},
    )
    assert r_rd.status_code == 200

    secret_custom = "tvcfg445566"
    secret_assign = "tvasn778899"
    r_tv = client.post(
        "/api/catalog/teamviewer-host",
        data={
            "custom_config_id": secret_custom,
            "assignment_id": secret_assign,
            "device_alias_template": "%COMPUTERNAME%",
        },
        files={"file": ("TeamViewer_Host.msi", b"FAKE-TV-MSI-4D", "application/octet-stream")},
    )
    assert r_tv.status_code == 200

    # Empty app_ids rejected
    r_empty = client.post("/api/live-bundles", json={"app_ids": []})
    assert r_empty.status_code == 400

    # Create Live / Ninite bundle
    r_create = client.post(
        "/api/live-bundles",
        json={
            "app_ids": ["7zip", "rustdesk", "teamviewer-host", "vscode"],
            "create_toolbox_shortcut": True,
            "label": "Servis Novak",
        },
    )
    assert r_create.status_code == 200
    created = r_create.json()
    pin = created["pin"]
    assert len(pin) == 4 and pin.isdigit()
    assert 1000 <= int(pin) <= 9999
    assert f"irm http://10.20.30.38:8085/r/{pin}|iex" in created["run_command"]
    assert created["cmd_download_url"] == f"/r/{pin}/install.cmd"
    assert created["create_toolbox_shortcut"] is True

    # Listed in GET /api/live-bundles
    r_list = client.get("/api/live-bundles")
    assert r_list.status_code == 200
    assert any(b["pin"] == pin and b["last_status"] == "pending" for b in r_list.json()["bundles"])

    # GET /r/{pin} returns compact UAC PowerShell bootstrapper
    r_entry = client.get(f"/r/{pin}")
    assert r_entry.status_code == 200
    assert "Start-Process powershell.exe -Verb RunAs" in r_entry.text
    assert f"/r/{pin}/status" in r_entry.text
    assert f"/r/{pin}/bootstrap.ps1" in r_entry.text

    # GET /r/{pin}/bootstrap.ps1 renders live_ninite script with apps + TV + RustDesk + shortcut (no Panther/New-LocalUser/Restart)
    r_ps1 = client.get(f"/r/{pin}/bootstrap.ps1")
    assert r_ps1.status_code == 200
    ps1_text = r_ps1.text
    assert "$LiveNiniteMode = $true" in ps1_text
    assert f'$LivePin = "{pin}"' in ps1_text
    assert "TeamViewer_Host.msi" in ps1_text
    assert secret_custom in ps1_text
    assert secret_assign in ps1_text
    assert "rustdesk-config.toml" in ps1_text
    assert "Microsoft.VisualStudioCode" in ps1_text
    assert "MAREL Servisny disk.url" in ps1_text
    assert "URL=http://10.20.30.38:8086/toolbox/" in ps1_text
    assert 'Send-DeployStatus -State "completed"' in ps1_text
    assert "New-LocalUser" not in ps1_text
    assert "Restart-Computer" not in ps1_text

    # GET /r/{pin}/install.cmd returns downloadable CRLF batch file
    r_cmd = client.get(f"/r/{pin}/install.cmd")
    assert r_cmd.status_code == 200
    assert "application/octet-stream" in r_cmd.headers["content-type"]
    assert f'filename="MAREL-Ninite-{pin}.cmd"' in r_cmd.headers["content-disposition"]
    assert "\r\n" in r_cmd.text
    assert f"irm http://10.20.30.38:8085/r/{pin}|iex" in r_cmd.text
    assert "-Verb RunAs" in r_cmd.text

    # POST /r/{pin}/status updates status, used_count, hostname & triggers HA notifier on completed
    ha_calls: list[tuple[str, str]] = []

    def fake_notify(title: str, message: str, data=None) -> bool:
        ha_calls.append((title, message))
        return True

    client.app.state.notifier.notify = fake_notify  # type: ignore[attr-defined]

    r_run = client.post(f"/r/{pin}/status", json={"status": "running", "hostname": "PC-NOVAK-01"})
    assert r_run.status_code == 200
    assert r_run.json()["bundle"]["last_status"] == "running"
    assert r_run.json()["bundle"]["used_count"] == 1
    assert r_run.json()["bundle"]["last_hostname"] == "PC-NOVAK-01"
    assert len(ha_calls) == 0

    r_done = client.post(
        f"/r/{pin}/status",
        json={"status": "completed", "hostname": "PC-NOVAK-01", "message": "4 apps installed"},
    )
    assert r_done.status_code == 200
    assert r_done.json()["bundle"]["last_status"] == "completed"
    assert r_done.json()["bundle"]["used_count"] == 1
    assert r_done.json()["ha_notified"] is True
    assert len(ha_calls) == 1
    assert "PC-NOVAK-01" in ha_calls[0][0]

    # Non-existent PIN returns 404 with Write-Error
    r_missing = client.get("/r/0000")
    assert r_missing.status_code == 404
    assert "Write-Error" in r_missing.text

    # Expire PIN in SQLite -> returns 410 with Write-Error
    past_iso = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat(timespec="seconds")
    conn = sqlite3.connect(str(db_path))
    conn.execute("UPDATE live_app_bundles SET expires_at = ? WHERE pin = ?", (past_iso, pin))
    conn.commit()
    conn.close()

    r_exp_entry = client.get(f"/r/{pin}")
    assert r_exp_entry.status_code == 410
    assert "Write-Error" in r_exp_entry.text
    assert client.get(f"/r/{pin}/bootstrap.ps1").status_code == 410
    assert client.get(f"/r/{pin}/install.cmd").status_code == 410

    # Web Cockpit UI contains Phase 4D controls and no literal http://
    r_ui = client.get("/")
    assert r_ui.status_code == 200
    assert "createLiveBundleBtn" in r_ui.text
    assert "createToolboxShortcutInput" in r_ui.text
    assert "toolboxFileInput" in r_ui.text
    assert "http://" not in r_ui.text

    # Cleanup TV host config
    client.delete("/api/catalog/teamviewer-host?delete_msi=true")
    assert not (data_dir / "cache" / "apps" / "TeamViewer_Host.msi").exists()


def test_phase4d_nginx_and_install_script_toolbox() -> None:
    import subprocess

    repo_root = Path(__file__).resolve().parents[1]
    nginx_conf = (repo_root / "config" / "nginx" / "marel-deploy.conf").read_text(encoding="utf-8")
    install_sh = repo_root / "scripts" / "install.sh"
    install_text = install_sh.read_text(encoding="utf-8")

    assert "toolbox" in nginx_conf
    assert "autoindex on;" in nginx_conf
    assert "toolbox" in install_text
    assert "autoindex on;" in install_text

    p_syntax = subprocess.run(["bash", "-n", str(install_sh)], capture_output=True, text=True, check=False)
    assert p_syntax.returncode == 0, p_syntax.stderr

    p_dry = subprocess.run(
        ["bash", str(install_sh), "--data-dir", "/tmp/marel-dry", "--dry-run"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert p_dry.returncode == 0, p_dry.stderr
    assert "toolbox" in p_dry.stdout


def test_deploy_cmd_conditional_offline_drivers(client: TestClient) -> None:
    mac = "aa:bb:cc:11:22:99"
    r = client.get(f"/api/winpe/deploy/{mac}.cmd?mode=deploy&confirmed=1")
    assert r.status_code == 200
    body = r.text
    assert 'curl.exe -fsI --connect-timeout 10 "http://10.20.30.38:8086/drivers/offline-drivers.tar"' in body
    assert "goto :after_drivers" in body
    assert ":after_drivers" in body
    assert body.index("curl.exe -fsI") < body.index("goto :after_drivers") < body.index(":after_drivers")


def test_winpe_builder_extract_and_status(tmp_path: Path, monkeypatch) -> None:
    from marel_deploy import winpe_builder

    data_dir = tmp_path / "deploy_winpe"
    data_dir.mkdir(parents=True)
    iso_path = tmp_path / "Win11_SK.iso"
    iso_path.write_bytes(b"FAKEISO")

    st_missing = winpe_builder.get_winpe_status(data_dir)
    assert st_missing["tier"] == "missing"
    assert st_missing["ready"] is False

    monkeypatch.setattr(winpe_builder.shutil, "which", lambda name: f"/usr/bin/{name}")

    slt_output = (
        "7-Zip [64] 16.02\n"
        "----------\n"
        "Path = sources/boot.wim\nAttributes = ....A\n\n"
        "Path = efi/microsoft/boot/bcd\nAttributes = ....A\n\n"
        "Path = boot/bcd\nAttributes = ....A\n\n"
        "Path = boot/boot.sdi\nAttributes = ....A\n\n"
        "Path = sources/install.wim\nAttributes = ....A\n\n"
    )

    calls: list[list[str]] = []

    def fake_run(cmd, *args, **kwargs):
        calls.append(list(cmd))

        class Proc:
            returncode = 0
            stdout = ""
            stderr = ""

        p = Proc()
        if cmd[:3] == ["7z", "l", "-slt"]:
            p.stdout = slt_output
        elif cmd[:2] == ["7z", "e"]:
            out_arg = next(x for x in cmd if x.startswith("-o"))
            out_dir = Path(out_arg[2:])
            member = cmd[-1]
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / Path(member).name).write_bytes(f"data:{member}".encode())
        elif cmd[:2] == ["wimlib-imagex", "export"]:
            assert cmd[3] == "1"
            assert "--boot" in cmd
            Path(cmd[4]).write_bytes(b"BASE-BOOT-WIM")
        elif cmd[:2] == ["wimlib-imagex", "extract"]:
            dest_arg = next(x for x in cmd if x.startswith("--dest-dir="))
            dest_dir = Path(dest_arg.split("=", 1)[1])
            dest_dir.mkdir(parents=True, exist_ok=True)
            for fn in ("curl.exe", "tar.exe", "archiveint.dll"):
                (dest_dir / fn).write_bytes(b"PE")
        elif cmd[:2] == ["wimlib-imagex", "update"]:
            stdin_txt = kwargs.get("input", "")
            assert "/Windows/System32/curl.exe" in stdin_txt
            assert "/Windows/System32/tar.exe" in stdin_txt
            assert "/Windows/System32/archiveint.dll" in stdin_txt
        return p

    monkeypatch.setattr(winpe_builder.subprocess, "run", fake_run)

    res = winpe_builder.extract_base_winpe_from_iso(iso_path=iso_path, data_dir=data_dir)
    assert res["ok"] is True
    assert res["skipped"] is False
    assert res["tier"] == "base"
    assert res["source_iso"] == "Win11_SK.iso"
    assert (data_dir / "winpe" / "boot.wim").is_file()
    assert (data_dir / "winpe" / "bcd").is_file()
    assert (data_dir / "winpe" / "bcd_bios").is_file()
    assert (data_dir / "winpe" / "boot.sdi").is_file()
    assert (data_dir / "winpe" / "winpe_meta.json").is_file()

    # Subsequent call without force skips
    res_skip = winpe_builder.extract_base_winpe_from_iso(iso_path=iso_path, data_dir=data_dir)
    assert res_skip["skipped"] is True

    # Health & catalog report base tier
    (data_dir / "winpe" / "wimboot").write_bytes(b"wimboot")
    (data_dir / "wim" / "win11-ltsc-2024").mkdir(parents=True)
    (data_dir / "wim" / "win11-ltsc-2024" / "install.wim").write_bytes(b"wim")
    repo_root = Path(__file__).resolve().parents[1]
    cfg = Settings(
        server_ip="10.20.30.38",
        files_url="http://10.20.30.38:8086",
        data_dir=data_dir,
        profiles_dir=repo_root / "config" / "profiles",
        templates_dir=repo_root / "templates",
        apps_catalog_path=repo_root / "config" / "apps_catalog.yaml",
        os_catalog_path=repo_root / "config" / "os_catalog.yaml",
        static_dir=repo_root / "static",
        db_path=tmp_path / "winpe_state.db",
        ha_token="",
    )
    app_client = TestClient(create_app(cfg))
    r_h = app_client.get("/health")
    assert r_h.status_code == 200
    assert r_h.json()["winpe_status"]["tier"] == "base"
    assert r_h.json()["artifacts"]["winpe_tier"] == "base"
    r_c = app_client.get("/api/catalog")
    assert r_c.status_code == 200
    assert r_c.json()["winpe"]["tier"] == "base"


def test_zero_password_and_zero_secrets_defaults(client: TestClient, monkeypatch) -> None:
    import subprocess
    from marel_deploy.config import load_settings

    monkeypatch.delenv("HA_URL", raising=False)
    monkeypatch.delenv("HA_NOTIFY_SERVICE", raising=False)
    monkeypatch.delenv("HA_TOKEN", raising=False)
    default_cfg = load_settings()
    assert default_cfg.ha_url == ""
    assert default_cfg.ha_notify_service == ""
    assert default_cfg.ha_token == ""

    repo_root = Path(__file__).resolve().parents[1]
    forbidden_lan = ".".join(("192", "168", "0", ""))
    embed_txt = (repo_root / "config" / "ipxe" / "embed.ipxe").read_text(encoding="utf-8")
    assert "proxydhcp/next-server" in embed_txt
    assert forbidden_lan not in embed_txt

    index_html = (repo_root / "static" / "index.html").read_text(encoding="utf-8")
    app_js = (repo_root / "static" / "app.js").read_text(encoding="utf-8")
    assert forbidden_lan not in index_html
    assert forbidden_lan not in app_js
    assert 'password: ""' in app_js

    for sh_name in ("bootstrap-install.sh", "marel-sync-network.sh", "export_hyperv_vhdx.sh", "install.sh"):
        sh_path = repo_root / "scripts" / sh_name
        p = subprocess.run(["bash", "-n", str(sh_path)], capture_output=True, text=True, check=False)
        assert p.returncode == 0, f"{sh_name}: {p.stderr}"

    assert client.get("/api/catalog/rustdesk-config").json()["exists"] is False
    tv_st = client.get("/api/catalog/teamviewer-host").json()
    assert tv_st["configured"] is False
    assert tv_st["msi_present"] is False
