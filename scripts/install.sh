#!/usr/bin/env bash
set -euo pipefail

# MAREL Deploy ("PXE-in-a-Box") — Portable Idempotent Installer
# Supports Debian 12+, Ubuntu 22.04+ and Proxmox LXC containers.

APP_DIR="/opt/marel-deploy"
DATA_DIR="/srv/deploy"
STATE_DIR="/var/lib/marel-deploy"
ETC_DIR="/etc/marel-deploy"
SERVICE_USER="mareldeploy"
RELEASE_REPO="fortezh/marel-deploy-public"
RELEASE_TAG="v1.0.0"
SKIP_RELEASE_ASSETS=0
WITH_FREE_TOOLS=0
WITH_LINUX_DESKTOP=0
CONFIGURE_FIREWALL=0
DRY_RUN=0

usage() {
  cat <<'EOF'
Použitie: scripts/install.sh [VOĽBY]

Voľby:
  --data-dir <cesta>      Cieľový dátový priečinok pre ISO/WIM/Cache (predvolene /srv/deploy)
  --app-dir <cesta>       Cieľový aplikačný priečinok (predvolene /opt/marel-deploy)
  --release-repo <repo>   GitHub repozitár pre binárne assety (predvolene fortezh/marel-deploy-public)
  --release-tag <tag>     Verzia GitHub Release (predvolene v1.0.0)
  --skip-release-assets   Preskočí sťahovanie iPXE/wimboot/marel-gui.exe z GitHub Releases
  --with-free-tools       Stiahne bezplatné IT nástroje (MemTest86+, ShredOS, GParted, Clonezilla, SystemRescue, Debian Netinst) + základnú app cache
  --with-linux-desktop    Stiahne aj Linux Mint Cinnamon live.iso (~2,9 GB)
  --configure-firewall    Ak je aktívny ufw, automaticky povolí porty 8085/tcp, 8086/tcp, 67/udp, 69/udp, 4011/udp
  --dry-run               Len vypíše detegovanú sieť a kroky bez zmien v systéme
  -h, --help              Zobrazí túto nápovedu
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --data-dir)
      DATA_DIR="${2:?Chýba hodnota pre --data-dir}"
      shift 2
      ;;
    --app-dir)
      APP_DIR="${2:?Chýba hodnota pre --app-dir}"
      shift 2
      ;;
    --release-repo)
      RELEASE_REPO="${2:?Chýba hodnota pre --release-repo}"
      shift 2
      ;;
    --release-tag)
      RELEASE_TAG="${2:?Chýba hodnota pre --release-tag}"
      shift 2
      ;;
    --skip-release-assets)
      SKIP_RELEASE_ASSETS=1
      shift
      ;;
    --with-free-tools)
      WITH_FREE_TOOLS=1
      shift
      ;;
    --with-linux-desktop)
      WITH_LINUX_DESKTOP=1
      shift
      ;;
    --configure-firewall)
      CONFIGURE_FIREWALL=1
      shift
      ;;
    --dry-run)
      DRY_RUN=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Neznámy prepínač: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

detect_network() {
  local route_line iface src_ip cidr net_addr
  route_line="$(ip -4 route get 1.1.1.1 2>/dev/null | head -n1 || true)"
  iface="$(echo "$route_line" | sed -n 's/.* dev \([^ ]*\).*/\1/p')"
  src_ip="$(echo "$route_line" | sed -n 's/.* src \([0-9.]*\).*/\1/p')"

  if [[ -z "$iface" ]]; then
    iface="$(ip -o -4 addr show scope global 2>/dev/null | awk 'NR==1{print $2}')"
  fi
  if [[ -z "$src_ip" && -n "$iface" ]]; then
    src_ip="$(ip -o -4 addr show dev "$iface" scope global 2>/dev/null | awk 'NR==1{split($4,a,"/"); print a[1]}')"
  fi
  cidr="$(ip -o -4 addr show dev "${iface:-eth0}" scope global 2>/dev/null | awk 'NR==1{print $4}')"
  if [[ -z "$src_ip" ]]; then
    src_ip="127.0.0.1"
  fi
  if [[ -n "$cidr" ]]; then
    net_addr="$(python3 -c "import ipaddress; print(str(ipaddress.ip_interface('${cidr}').network.network_address))" 2>/dev/null || echo "${src_ip%.*}.0")"
  else
    net_addr="${src_ip%.*}.0"
  fi
  echo "${iface:-eth0}|${src_ip}|${net_addr}"
}

IFS='|' read -r DETECTED_IFACE DETECTED_IP DETECTED_SUBNET <<< "$(detect_network)"

echo "[marel-deploy] Konfigurácia inštalácie:"
echo "  - Zdroj kódu     : ${REPO_ROOT}"
echo "  - App dir        : ${APP_DIR}"
echo "  - Data dir       : ${DATA_DIR}"
echo "  - State dir      : ${STATE_DIR}"
echo "  - Sieť           : iface=${DETECTED_IFACE}, ip=${DETECTED_IP}, subnet=${DETECTED_SUBNET}"
echo "  - Režim          : $([[ $DRY_RUN -eq 1 ]] && echo 'DRY-RUN (bez zmien)' || echo 'LIVE INSTALL')"

if [[ $DRY_RUN -eq 1 ]]; then
  echo "[dry-run] Krok 1: apt-get install -y python3 python3-venv python3-pip nginx dnsmasq wimtools p7zip-full curl iproute2 git ca-certificates"
  echo "[dry-run] Krok 2: vytvorenie používateľa ${SERVICE_USER} a adresárov ${DATA_DIR}/{wim,linux,tools,winpe/tools,cache/apps,cache/odt,dropzone,.incoming,toolbox,tftp,drivers,logs}"
  echo "[dry-run] Krok 3: synchronizácia kódu do ${APP_DIR} + python3 -m venv ${APP_DIR}/.venv + pip install -e ${APP_DIR}"
  echo "[dry-run] Krok 4: stiahnutie & SHA-256 overenie release assets (${RELEASE_REPO}@${RELEASE_TAG}: ipxe.efi, snponly.efi, undionly.kpxe, wimboot, marel-gui.exe)"
  echo "[dry-run] Krok 5: sync_oui_db.py --output ${DATA_DIR}/cache/oui.json (s --offline fallbackom)"
  echo "[dry-run] Krok 6: inštalácia scripts/marel-sync-network.sh + /etc/systemd/system/dnsmasq.service.d/marel-sync.conf + /etc/dnsmasq.d/marel-deploy.conf"
  echo "[dry-run] Krok 7: generovanie /etc/nginx/sites-available/marel-deploy (:8086 -> ${DATA_DIR}) + /etc/marel-deploy/.env + marel-deploy.service"
  echo "[dry-run] Krok 8: systemctl enable --now dnsmasq nginx marel-deploy.service (+ ufw kontrola)"
  if [[ $WITH_FREE_TOOLS -eq 1 ]]; then
    echo "[dry-run] Krok 9 (--with-free-tools): sync_os_catalog.py --deploy-root ${DATA_DIR} --free-only + sync_app_cache.py --data-dir ${DATA_DIR} --core-only"
  fi
  if [[ $WITH_LINUX_DESKTOP -eq 1 ]]; then
    echo "[dry-run] Krok 10 (--with-linux-desktop): sync_os_catalog.py --deploy-root ${DATA_DIR} --only linux-mint-cinnamon"
  fi
  exit 0
fi

if [[ "${EUID}" -ne 0 ]]; then
  echo "CHYBA: Na ostrú inštaláciu spusti skript ako root (alebo použi --dry-run)." >&2
  exit 1
fi

export DEBIAN_FRONTEND=noninteractive
timeout 300 apt-get update
timeout 300 apt-get install -y \
  python3 python3-venv python3-pip \
  nginx dnsmasq wimtools p7zip-full curl iproute2 git ca-certificates

if ! id -u "${SERVICE_USER}" >/dev/null 2>&1; then
  useradd --system --home-dir "${STATE_DIR}" --shell /usr/sbin/nologin "${SERVICE_USER}"
fi
usermod -aG systemd-journal "${SERVICE_USER}" || true

mkdir -p \
  "${APP_DIR}" \
  "${STATE_DIR}" \
  "${ETC_DIR}" \
  "${DATA_DIR}/wim" \
  "${DATA_DIR}/linux" \
  "${DATA_DIR}/tools" \
  "${DATA_DIR}/winpe/tools" \
  "${DATA_DIR}/cache/apps" \
  "${DATA_DIR}/cache/odt" \
  "${DATA_DIR}/dropzone" \
  "${DATA_DIR}/.incoming" \
  "${DATA_DIR}/toolbox" \
  "${DATA_DIR}/tftp" \
  "${DATA_DIR}/drivers" \
  "${DATA_DIR}/logs"

if [[ "$(realpath "${REPO_ROOT}")" != "$(realpath "${APP_DIR}")" ]]; then
  cp -a "${REPO_ROOT}/src" "${REPO_ROOT}/static" "${REPO_ROOT}/templates" "${REPO_ROOT}/config" "${REPO_ROOT}/scripts" "${APP_DIR}/"
  cp -a "${REPO_ROOT}/pyproject.toml" "${REPO_ROOT}/README.md" "${APP_DIR}/"
fi
chmod +x "${APP_DIR}/scripts/"*.sh "${APP_DIR}/scripts/"*.py 2>/dev/null || true

if [[ ! -d "${APP_DIR}/.venv" ]]; then
  python3 -m venv "${APP_DIR}/.venv"
fi
"${APP_DIR}/.venv/bin/pip" install --upgrade pip
"${APP_DIR}/.venv/bin/pip" install -e "${APP_DIR}"

# Download and verify open-source release binaries (ipxe.efi, snponly.efi, undionly.kpxe, wimboot, marel-gui.exe)
if [[ "${SKIP_RELEASE_ASSETS}" -eq 0 ]]; then
  if [[ "${RELEASE_TAG}" == "latest" ]]; then
    RELEASE_BASE_URL="https://github.com/${RELEASE_REPO}/releases/latest/download"
  else
    RELEASE_BASE_URL="https://github.com/${RELEASE_REPO}/releases/download/${RELEASE_TAG}"
  fi
  TMP_ASSETS="$(mktemp -d)"
  trap 'rm -rf "${TMP_ASSETS}"' EXIT
  echo "[marel-deploy] Sťahujem release assety z ${RELEASE_BASE_URL} ..."
  for asset in SHA256SUMS ipxe.efi snponly.efi undionly.kpxe wimboot marel-gui.exe marel-gui.exe.sha256; do
    curl -fsSL --retry 3 --connect-timeout 15 -o "${TMP_ASSETS}/${asset}" "${RELEASE_BASE_URL}/${asset}"
  done
  (cd "${TMP_ASSETS}" && sha256sum -c SHA256SUMS)
  install -m 0644 "${TMP_ASSETS}/ipxe.efi" "${DATA_DIR}/tftp/ipxe.efi"
  install -m 0644 "${TMP_ASSETS}/snponly.efi" "${DATA_DIR}/tftp/snponly.efi"
  install -m 0644 "${TMP_ASSETS}/undionly.kpxe" "${DATA_DIR}/tftp/undionly.kpxe"
  install -m 0644 "${TMP_ASSETS}/wimboot" "${DATA_DIR}/winpe/wimboot"
  install -m 0644 "${TMP_ASSETS}/marel-gui.exe" "${DATA_DIR}/winpe/tools/marel-gui.exe"
  install -m 0644 "${TMP_ASSETS}/marel-gui.exe.sha256" "${DATA_DIR}/winpe/tools/marel-gui.exe.sha256"
  rm -rf "${TMP_ASSETS}"
  trap - EXIT
fi

# Sync local IEEE/Wireshark OUI vendor database (with offline fallback)
echo "[marel-deploy] Synchronizujem OUI databázu výrobcov sieťových kariet..."
if ! "${APP_DIR}/.venv/bin/python" "${APP_DIR}/scripts/sync_oui_db.py" --output "${DATA_DIR}/cache/oui.json"; then
  echo "[marel-deploy] Online OUI sync zlyhal, používam --offline fallback..."
  "${APP_DIR}/.venv/bin/python" "${APP_DIR}/scripts/sync_oui_db.py" --offline --output "${DATA_DIR}/cache/oui.json"
fi

# Ownership & permissions (mareldeploy writes, nginx www-data reads)
chown -R "${SERVICE_USER}:${SERVICE_USER}" "${APP_DIR}" "${STATE_DIR}" \
  "${DATA_DIR}/wim" "${DATA_DIR}/linux" "${DATA_DIR}/tools" "${DATA_DIR}/winpe" \
  "${DATA_DIR}/cache" "${DATA_DIR}/dropzone" "${DATA_DIR}/.incoming" "${DATA_DIR}/toolbox" "${DATA_DIR}/logs"
chmod -R a+rX "${DATA_DIR}"

# Environment file (Zero-Hardcode IP; MAREL_DEPLOY_DATA_DIR set to custom path)
if [[ ! -f "${ETC_DIR}/.env" ]]; then
  cat > "${ETC_DIR}/.env" <<EOF
MAREL_DEPLOY_HOST=0.0.0.0
MAREL_DEPLOY_PORT=8085
MAREL_DEPLOY_FILES_PORT=8086
MAREL_DEPLOY_DATA_DIR=${DATA_DIR}
MAREL_DEPLOY_PROFILES_DIR=${APP_DIR}/config/profiles
MAREL_DEPLOY_TEMPLATES_DIR=${APP_DIR}/templates
MAREL_DEPLOY_APPS_CATALOG=${APP_DIR}/config/apps_catalog.yaml
MAREL_DEPLOY_OS_CATALOG=${APP_DIR}/config/os_catalog.yaml
MAREL_DEPLOY_STATIC_DIR=${APP_DIR}/static
MAREL_DEPLOY_DB_PATH=${STATE_DIR}/state.db
MAREL_DEPLOY_MENU_TIMEOUT_MS=10000
EOF
  chmod 640 "${ETC_DIR}/.env"
  chown root:"${SERVICE_USER}" "${ETC_DIR}/.env"
fi

# dnsmasq ProxyDHCP auto-adaptation (non-conflicting: port=0 disables DNS, proxy mode never leases IP)
mkdir -p /etc/systemd/system/dnsmasq.service.d
cat > /etc/systemd/system/dnsmasq.service.d/marel-sync.conf <<EOF
[Service]
ExecStartPre=${APP_DIR}/scripts/marel-sync-network.sh
EOF
"${APP_DIR}/scripts/marel-sync-network.sh"

# Nginx :8086
cat > /etc/nginx/sites-available/marel-deploy <<EOF
server {
    listen 8086 default_server;
    server_name _;
    root ${DATA_DIR};
    sendfile on;
    tcp_nopush on;
    tcp_nodelay on;
    aio threads;
    directio 4m;
    output_buffers 2 1m;
    keepalive_timeout 65;

    location = /nginx-health {
        access_log off;
        add_header Content-Type text/plain;
        return 200 "ok\n";
    }

    location = /toolbox {
        return 301 /toolbox/;
    }

    location ~ ^/(wim|winpe|drivers|cache|iso|linux|tools|os|toolbox)/ {
        autoindex on;
        autoindex_exact_size off;
        autoindex_localtime on;
        add_header Cache-Control "no-store";
    }

    location / {
        return 403;
    }
}
EOF
ln -sf /etc/nginx/sites-available/marel-deploy /etc/nginx/sites-enabled/marel-deploy
rm -f /etc/nginx/sites-enabled/default

# Systemd service (:8085)
cat > /etc/systemd/system/marel-deploy.service <<EOF
[Unit]
Description=MAREL Deploy FastAPI Control Plane (:8085)
After=network-online.target nginx.service
Wants=network-online.target

[Service]
Type=simple
User=${SERVICE_USER}
Group=${SERVICE_USER}
SupplementaryGroups=systemd-journal
WorkingDirectory=${APP_DIR}
EnvironmentFile=-${ETC_DIR}/.env
EnvironmentFile=-${ETC_DIR}/secrets.env
ExecStart=${APP_DIR}/.venv/bin/uvicorn marel_deploy.app:create_app --factory --host 0.0.0.0 --port 8085
Restart=on-failure
RestartSec=3
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true
ReadWritePaths=${STATE_DIR} ${DATA_DIR}

[Install]
WantedBy=multi-user.target
EOF

nginx -t
systemctl daemon-reload
systemctl enable --now dnsmasq nginx marel-deploy.service
systemctl restart dnsmasq nginx marel-deploy.service

if command -v ufw >/dev/null 2>&1 && ufw status 2>/dev/null | grep -qi "Status: active"; then
  if [[ "${CONFIGURE_FIREWALL}" -eq 1 ]]; then
    echo "[marel-deploy] Konfigurujem UFW pravidlá pre MAREL-Deploy..."
    ufw allow 8085/tcp comment "MAREL Deploy Web Cockpit & API"
    ufw allow 8086/tcp comment "MAREL Deploy HTTP Files (Nginx)"
    ufw allow 67/udp comment "MAREL Deploy ProxyDHCP"
    ufw allow 69/udp comment "MAREL Deploy TFTP"
    ufw allow 4011/udp comment "MAREL Deploy PXE ProxyDHCP"
  else
    echo "[marel-deploy] UPOZORNENIE: UFW firewall je aktívny! Ak klienti nevidia PXE/HTTP, spusti:"
    echo "  sudo ufw allow 8085/tcp && sudo ufw allow 8086/tcp && sudo ufw allow 67/udp && sudo ufw allow 69/udp && sudo ufw allow 4011/udp"
  fi
fi

if [[ "${WITH_FREE_TOOLS}" -eq 1 ]]; then
  echo "[marel-deploy] Sťahujem bezplatné IT nástroje & Debian Netinst (--free-only)..."
  "${APP_DIR}/.venv/bin/python" "${APP_DIR}/scripts/sync_os_catalog.py" \
    --deploy-root "${DATA_DIR}" --iso-dir "${DATA_DIR}/dropzone" --free-only --time-budget 600
  echo "[marel-deploy] Sťahujem základnú lokálnu cache bezplatných aplikácií (--core-only)..."
  "${APP_DIR}/.venv/bin/python" "${APP_DIR}/scripts/sync_app_cache.py" \
    --catalog "${APP_DIR}/config/apps_catalog.yaml" \
    --data-dir "${DATA_DIR}" --cache-dir "${DATA_DIR}/cache/apps" --odt-dir "${DATA_DIR}/cache/odt" --core-only || true
fi

if [[ "${WITH_LINUX_DESKTOP}" -eq 1 ]]; then
  echo "[marel-deploy] Sťahujem Linux Mint Cinnamon live.iso..."
  "${APP_DIR}/.venv/bin/python" "${APP_DIR}/scripts/sync_os_catalog.py" \
    --deploy-root "${DATA_DIR}" --iso-dir "${DATA_DIR}/dropzone" --only linux-mint-cinnamon --time-budget 900
fi

chown -R "${SERVICE_USER}:${SERVICE_USER}" "${DATA_DIR}/wim" "${DATA_DIR}/linux" "${DATA_DIR}/tools" "${DATA_DIR}/cache" 2>/dev/null || true
chmod -R a+rX "${DATA_DIR}"

echo "[marel-deploy] Nasadenie hotové: http://${DETECTED_IP}:8085/ (API+Cockpit) a http://${DETECTED_IP}:8086/ (Nginx)"
echo "[marel-deploy] Ďalší krok: Otvor http://${DETECTED_IP}:8085/ -> Karta 2 -> Nahraj Windows 10/11 ISO (Base WinPE sa vytvorí automaticky)."
