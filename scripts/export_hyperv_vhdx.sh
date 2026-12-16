#!/usr/bin/env bash
set -euo pipefail

# Build bootable 2-disk Hyper-V Generation 2 (UEFI) appliance images:
#   1) marel-os.vhdx   (Debian 12 UEFI + hyperv-daemons + /opt/marel-deploy + auto-dnsmasq)
#   2) marel-data.vhdx (ext4 LABEL=MAREL_DATA with sanitized /srv/deploy payload)
#
# Runs on a Linux host with qemu-img, parted, sgdisk, mkfs.fat, mkfs.ext4, chroot, rsync, tar, zstd.

SOURCE_DATA="/srv/deploy"
OUTPUT_DIR=""
OS_TEMPLATE=""
APP_SOURCE="/opt/marel-deploy"
OS_SIZE_GB=16
DATA_SIZE_GB=120
SANITIZE=0
DO_OS=1
DO_DATA=1
MAREL_UID="0"
MAREL_GID="0"

usage() {
  cat <<'EOF'
Použitie: scripts/export_hyperv_vhdx.sh --output-dir <cesta> [VOĽBY]

Voľby:
  --output-dir <cesta>     Výstupný priečinok pre marel-os.vhdx a marel-data.vhdx (povinné)
  --source-data <cesta>    Zdrojový priečinok dát (predvolene /srv/deploy)
  --app-source <cesta>     Čistý zdrojový kód marel-deploy bez tajomstiev (predvolene /opt/marel-deploy)
  --os-template <tar.zst>  Debian 12 rootfs tarball (.tar.zst / .tar.gz) pre tvorbu marel-os.vhdx
  --os-size-gb <N>         Virtuálna veľkosť marel-os.vhdx v GB (predvolene 16)
  --data-size-gb <N>       Virtuálna veľkosť marel-data.vhdx v GB (predvolene 120)
  --sanitize               Prísna sanitizácia: odstráni iso/*, boot-stock.wim, rustdesk-config.toml,
                           teamviewer-host.json, TeamViewer_Host.msi, cache/tftp-backup/*, toolbox/*, dropzone/*, logs/* a state.db
  --os-only                Vygeneruje len marel-os.vhdx
  --data-only              Vygeneruje len marel-data.vhdx
  --marel-uid <UID>        UID vlastníka pre dátový disk pri --data-only (predvolene 0)
  --marel-gid <GID>        GID vlastníka pre dátový disk pri --data-only (predvolene 0)
  -h, --help               Zobrazí nápovedu
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --output-dir) OUTPUT_DIR="${2:?}"; shift 2 ;;
    --source-data) SOURCE_DATA="${2:?}"; shift 2 ;;
    --app-source) APP_SOURCE="${2:?}"; shift 2 ;;
    --os-template) OS_TEMPLATE="${2:?}"; shift 2 ;;
    --os-size-gb) OS_SIZE_GB="${2:?}"; shift 2 ;;
    --data-size-gb) DATA_SIZE_GB="${2:?}"; shift 2 ;;
    --sanitize) SANITIZE=1; shift ;;
    --os-only) DO_OS=1; DO_DATA=0; shift ;;
    --data-only) DO_OS=0; DO_DATA=1; shift ;;
    --marel-uid) MAREL_UID="${2:?}"; shift 2 ;;
    --marel-gid) MAREL_GID="${2:?}"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Neznámy prepínač: $1" >&2; usage >&2; exit 2 ;;
  esac
done

if [[ "${EUID}" -ne 0 ]]; then
  echo "CHYBA: Spusti ako root." >&2
  exit 1
fi

if [[ -z "${OUTPUT_DIR}" ]]; then
  echo "CHYBA: Zadaj --output-dir." >&2
  usage >&2
  exit 2
fi

for cmd in qemu-img parted mkfs.fat mkfs.ext4 losetup mount umount rsync; do
  if ! command -v "$cmd" >/dev/null 2>&1; then
    echo "CHYBA: Chýba príkaz '$cmd'." >&2
    exit 1
  fi
done

mkdir -p "${OUTPUT_DIR}"
WORK_DIR="$(mktemp -d -p "${OUTPUT_DIR}" .vhdx-work-XXXXXX)"

LOOP_OS=""
LOOP_DATA=""
MNT_OS="${WORK_DIR}/mnt-os"
MNT_DATA="${WORK_DIR}/mnt-data"

cleanup() {
  set +e
  for mp in "${MNT_OS}/dev/pts" "${MNT_OS}/dev" "${MNT_OS}/proc" "${MNT_OS}/sys" "${MNT_OS}/run" "${MNT_OS}/boot/efi" "${MNT_OS}" "${MNT_DATA}"; do
    if mountpoint -q "$mp" 2>/dev/null; then
      umount -lf "$mp" 2>/dev/null || true
    fi
  done
  [[ -n "${LOOP_OS}" ]] && losetup -d "${LOOP_OS}" 2>/dev/null || true
  [[ -n "${LOOP_DATA}" ]] && losetup -d "${LOOP_DATA}" 2>/dev/null || true
  rm -rf "${WORK_DIR}"
}
trap cleanup EXIT

build_os_vhdx() {
  if [[ -z "${OS_TEMPLATE}" || ! -f "${OS_TEMPLATE}" ]]; then
    echo "CHYBA: Pre marel-os.vhdx je potrebný platný --os-template <debian-12-*.tar.zst>." >&2
    exit 1
  fi
  if [[ ! -d "${APP_SOURCE}/src/marel_deploy" ]]; then
    echo "CHYBA: Neplatný --app-source: ${APP_SOURCE}" >&2
    exit 1
  fi

  local os_raw="${WORK_DIR}/marel-os.raw"
  local os_vhdx="${OUTPUT_DIR}/marel-os.vhdx"
  echo "[1/2] Vytváram marel-os.vhdx (${OS_SIZE_GB}G UEFI Debian 12 + Hyper-V daemons)..."
  truncate -s "${OS_SIZE_GB}G" "${os_raw}"
  parted -s "${os_raw}" mklabel gpt
  parted -s "${os_raw}" mkpart ESP fat32 1MiB 513MiB
  parted -s "${os_raw}" set 1 esp on
  parted -s "${os_raw}" mkpart root ext4 513MiB 100%

  LOOP_OS="$(losetup --find --show --partscan "${os_raw}")"
  local part_efi="${LOOP_OS}p1"
  local part_root="${LOOP_OS}p2"
  for _ in $(seq 1 20); do
    [[ -b "${part_root}" ]] && break
    partprobe "${LOOP_OS}" 2>/dev/null || true
    sleep 0.2
  done

  mkfs.fat -F32 -n EFI "${part_efi}" >/dev/null
  mkfs.ext4 -F -L MAREL_OS "${part_root}" >/dev/null

  mkdir -p "${MNT_OS}"
  mount "${part_root}" "${MNT_OS}"
  mkdir -p "${MNT_OS}/boot/efi"
  mount "${part_efi}" "${MNT_OS}/boot/efi"

  echo "  -> Rozbaľujem Debian 12 rootfs..."
  case "${OS_TEMPLATE}" in
    *.tar.zst) tar --zstd -xpf "${OS_TEMPLATE}" -C "${MNT_OS}" --numeric-owner ;;
    *.tar.gz|*.tgz) tar -xzpf "${OS_TEMPLATE}" -C "${MNT_OS}" --numeric-owner ;;
    *) tar -xpf "${OS_TEMPLATE}" -C "${MNT_OS}" --numeric-owner ;;
  esac

  rm -f "${MNT_OS}/etc/resolv.conf"
  cp -f /etc/resolv.conf "${MNT_OS}/etc/resolv.conf"
  cp -f /etc/resolv.conf "${MNT_OS}/tmp/resolv.conf.host"
  mount --bind /dev "${MNT_OS}/dev"
  mount --bind /dev/pts "${MNT_OS}/dev/pts"
  mount -t proc proc "${MNT_OS}/proc"
  mount -t sysfs sysfs "${MNT_OS}/sys"
  mkdir -p "${MNT_OS}/run"
  mount -t tmpfs tmpfs "${MNT_OS}/run"

  # Copy clean marel-deploy source into /opt/marel-deploy inside OS image
  mkdir -p "${MNT_OS}/opt/marel-deploy"
  rsync -a \
    --exclude='.git' --exclude='.venv' --exclude='__pycache__' --exclude='*.pyc' \
    --exclude='*.egg-info' --exclude='.pytest_cache' --exclude='winpe-gui/build' \
    "${APP_SOURCE}/" "${MNT_OS}/opt/marel-deploy/"

  cat > "${MNT_OS}/etc/fstab" <<'EOF'
LABEL=MAREL_OS   /           ext4  errors=remount-ro,noatime  0 1
LABEL=EFI        /boot/efi   vfat  umask=0077                 0 1
LABEL=MAREL_DATA /srv/deploy ext4  defaults,noatime,nofail    0 2
EOF

  echo "marel-deploy" > "${MNT_OS}/etc/hostname"
  cat > "${MNT_OS}/etc/hosts" <<'EOF'
127.0.0.1 localhost
127.0.1.1 marel-deploy
::1       localhost ip6-localhost ip6-loopback
EOF

  cat > "${MNT_OS}/etc/network/interfaces" <<'IF_EOF'
auto lo
iface lo inet loopback
IF_EOF
  rm -f "${MNT_OS}/etc/network/interfaces.d/"*

  mkdir -p "${MNT_OS}/etc/systemd/network"
  cat > "${MNT_OS}/etc/systemd/network/20-wired-dhcp.network" <<'EOF'
[Match]
Name=en* eth*

[Network]
DHCP=yes
EOF

  cat > "${MNT_OS}/tmp/configure_os.sh" <<'CHROOT_EOF'
#!/usr/bin/env bash
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
export PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"

apt-get update
apt-get install -y --no-install-recommends \
  linux-image-amd64 grub-efi-amd64 shim-signed \
  hyperv-daemons openssh-server systemd-resolved systemd-timesyncd ca-certificates \
  python3 python3-venv python3-pip nginx dnsmasq wimtools p7zip-full curl iproute2 git

rm -f /etc/resolv.conf
cp -f /tmp/resolv.conf.host /etc/resolv.conf
rm -f /tmp/resolv.conf.host

if ! id -u mareldeploy >/dev/null 2>&1; then
  useradd --system --home-dir /var/lib/marel-deploy --shell /usr/sbin/nologin mareldeploy
fi
usermod -aG systemd-journal mareldeploy || true

mkdir -p /srv/deploy /var/lib/marel-deploy /etc/marel-deploy /etc/systemd/system/dnsmasq.service.d
chmod +x /opt/marel-deploy/scripts/*.sh /opt/marel-deploy/scripts/*.py 2>/dev/null || true

python3 -m venv /opt/marel-deploy/.venv
/opt/marel-deploy/.venv/bin/pip install --upgrade pip
/opt/marel-deploy/.venv/bin/pip install -e /opt/marel-deploy

chown -R mareldeploy:mareldeploy /opt/marel-deploy /var/lib/marel-deploy

cat > /etc/marel-deploy/.env <<'ENV_EOF'
MAREL_DEPLOY_HOST=0.0.0.0
MAREL_DEPLOY_PORT=8085
MAREL_DEPLOY_FILES_PORT=8086
MAREL_DEPLOY_DATA_DIR=/srv/deploy
MAREL_DEPLOY_PROFILES_DIR=/opt/marel-deploy/config/profiles
MAREL_DEPLOY_TEMPLATES_DIR=/opt/marel-deploy/templates
MAREL_DEPLOY_APPS_CATALOG=/opt/marel-deploy/config/apps_catalog.yaml
MAREL_DEPLOY_OS_CATALOG=/opt/marel-deploy/config/os_catalog.yaml
MAREL_DEPLOY_STATIC_DIR=/opt/marel-deploy/static
MAREL_DEPLOY_DB_PATH=/var/lib/marel-deploy/state.db
MAREL_DEPLOY_MENU_TIMEOUT_MS=10000
HA_URL=
HA_NOTIFY_SERVICE=
HA_TOKEN=
ENV_EOF
chmod 640 /etc/marel-deploy/.env
chown root:mareldeploy /etc/marel-deploy/.env

cat > /etc/systemd/system/dnsmasq.service.d/marel-sync.conf <<'DNS_EOF'
[Service]
ExecStartPre=/opt/marel-deploy/scripts/marel-sync-network.sh
DNS_EOF
cp -f /opt/marel-deploy/config/dnsmasq/marel-deploy.conf /etc/dnsmasq.d/marel-deploy.conf

cat > /etc/nginx/sites-available/marel-deploy <<'NGINX_EOF'
server {
    listen 8086 default_server;
    server_name _;
    root /srv/deploy;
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
NGINX_EOF
ln -sf /etc/nginx/sites-available/marel-deploy /etc/nginx/sites-enabled/marel-deploy
rm -f /etc/nginx/sites-enabled/default

cat > /etc/systemd/system/marel-deploy.service <<'SVC_EOF'
[Unit]
Description=MAREL Deploy FastAPI Control Plane (:8085)
After=network-online.target nginx.service srv-deploy.mount
Wants=network-online.target

[Service]
Type=simple
User=mareldeploy
Group=mareldeploy
SupplementaryGroups=systemd-journal
WorkingDirectory=/opt/marel-deploy
EnvironmentFile=-/etc/marel-deploy/.env
EnvironmentFile=-/etc/marel-deploy/secrets.env
ExecStart=/opt/marel-deploy/.venv/bin/uvicorn marel_deploy.app:create_app --factory --host 0.0.0.0 --port 8085
Restart=on-failure
RestartSec=3
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true
ReadWritePaths=/var/lib/marel-deploy /srv/deploy

[Install]
WantedBy=multi-user.target
SVC_EOF

# Add a first-boot console reminder to set root password & check IP
cat > /etc/issue <<'ISSUE_EOF'
MAREL Deploy Appliance (Hyper-V Generation 2)
Log in as 'root' on the local Hyper-V console to set your own password.
Web Cockpit: http://<VM-IP>:8085/   Files: http://<VM-IP>:8086/

ISSUE_EOF

# Zero-Password hygiene: require interactive password setup on first local console login,
# while disabling empty-password SSH logins.
passwd -d root
chage -d 0 root
sed -i 's/^#*PermitEmptyPasswords.*/PermitEmptyPasswords no/' /etc/ssh/sshd_config
sed -i 's/^#*PermitRootLogin.*/PermitRootLogin prohibit-password/' /etc/ssh/sshd_config

grub-install --target=x86_64-efi --efi-directory=/boot/efi --bootloader-id=debian --removable --no-nvram
update-grub

systemctl enable systemd-networkd systemd-resolved ssh dnsmasq nginx marel-deploy.service hv-fcopy-daemon hv-kvp-daemon hv-vss-daemon || true

rm -f /etc/ssh/ssh_host_*
truncate -s 0 /etc/machine-id
rm -f /var/lib/dbus/machine-id
apt-get clean
rm -rf /var/lib/apt/lists/*
CHROOT_EOF

  chmod +x "${MNT_OS}/tmp/configure_os.sh"
  chroot "${MNT_OS}" /tmp/configure_os.sh
  MAREL_UID="$(chroot "${MNT_OS}" id -u mareldeploy)"
  MAREL_GID="$(chroot "${MNT_OS}" id -g mareldeploy)"
  rm -f "${MNT_OS}/tmp/configure_os.sh" "${MNT_OS}/etc/resolv.conf"
  ln -sf /run/systemd/resolve/stub-resolv.conf "${MNT_OS}/etc/resolv.conf"

  # Zero-Leak & Zero-Password OS image audit
  if [[ -e "${MNT_OS}/var/lib/marel-deploy/state.db" ]]; then
    echo "CHYBA: OS audit zlyhal — nájdený state.db v OS obraze." >&2
    exit 1
  fi
  for empty_key in HA_URL HA_NOTIFY_SERVICE HA_TOKEN; do
    if ! grep -qx "${empty_key}=" "${MNT_OS}/etc/marel-deploy/.env"; then
      echo "CHYBA: OS audit zlyhal — ${empty_key} v /etc/marel-deploy/.env nie je prázdne." >&2
      exit 1
    fi
  done
  if grep -qE '192\.168\.[0-9]+\.[0-9]+|\.eu(/|$)' "${MNT_OS}/etc/marel-deploy/.env"; then
    echo "CHYBA: OS audit zlyhal — nájdená interná adresa v /etc/marel-deploy/.env." >&2
    exit 1
  fi
  if ! chroot "${MNT_OS}" passwd -S root | grep -qE '^root[[:space:]]+NP([[:space:]]|$)'; then
    echo "CHYBA: OS audit zlyhal — root účet nemá prázdny NP stav pre prvotné lokálne nastavenie." >&2
    exit 1
  fi
  if ! grep -qE '^[[:space:]]*PermitEmptyPasswords[[:space:]]+no' "${MNT_OS}/etc/ssh/sshd_config"; then
    echo "CHYBA: OS audit zlyhal — chýba PermitEmptyPasswords no v sshd_config." >&2
    exit 1
  fi
  echo "OS_AUDIT=PASS"

  umount "${MNT_OS}/dev/pts" "${MNT_OS}/dev" "${MNT_OS}/proc" "${MNT_OS}/sys" "${MNT_OS}/run" "${MNT_OS}/boot/efi" "${MNT_OS}"
  losetup -d "${LOOP_OS}"
  LOOP_OS=""

  echo "  -> Konvertujem ${os_raw} -> ${os_vhdx}..."
  rm -f "${os_vhdx}"
  qemu-img convert -p -f raw -O vhdx -o subformat=dynamic "${os_raw}" "${os_vhdx}"
  rm -f "${os_raw}"
}

build_data_vhdx() {
  if [[ ! -d "${SOURCE_DATA}" ]]; then
    echo "CHYBA: Zdrojový priečinok ${SOURCE_DATA} neexistuje." >&2
    exit 1
  fi

  local data_raw="${WORK_DIR}/marel-data.raw"
  local data_vhdx="${OUTPUT_DIR}/marel-data.vhdx"
  echo "[2/2] Vytváram marel-data.vhdx (${DATA_SIZE_GB}G ext4 LABEL=MAREL_DATA, sanitize=${SANITIZE})..."
  truncate -s "${DATA_SIZE_GB}G" "${data_raw}"
  mkfs.ext4 -F -L MAREL_DATA "${data_raw}" >/dev/null

  mkdir -p "${MNT_DATA}"
  LOOP_DATA="$(losetup --find --show "${data_raw}")"
  mount "${LOOP_DATA}" "${MNT_DATA}"

  local -a rsync_opts=(-rlptDH --info=progress2)
  if [[ "${SANITIZE}" -eq 1 ]]; then
    rsync_opts+=(
      --exclude='iso/*'
      --exclude='winpe/boot-stock.wim'
      --exclude='cache/apps/rustdesk-config.toml'
      --exclude='cache/apps/teamviewer-host.json'
      --exclude='cache/apps/TeamViewer_Host.msi'
      --exclude='cache/tftp-backup'
      --exclude='cache/tftp-backup/*'
      --exclude='toolbox/*'
      --exclude='dropzone/*'
      --exclude='.incoming/*'
      --exclude='logs/*'
    )
  fi

  rsync "${rsync_opts[@]}" "${SOURCE_DATA}/" "${MNT_DATA}/"

  # Ensure standard directory skeleton exists even after exclusions
  mkdir -p \
    "${MNT_DATA}/wim" "${MNT_DATA}/linux" "${MNT_DATA}/tools" \
    "${MNT_DATA}/winpe/tools" "${MNT_DATA}/cache/apps" "${MNT_DATA}/cache/odt" \
    "${MNT_DATA}/dropzone" "${MNT_DATA}/.incoming" "${MNT_DATA}/toolbox" \
    "${MNT_DATA}/tftp" "${MNT_DATA}/drivers" "${MNT_DATA}/logs"

  if [[ "${SANITIZE}" -eq 1 ]]; then
    if [[ -f "${MNT_DATA}/os_catalog_manifest.json" ]]; then
      python3 - "${MNT_DATA}/os_catalog_manifest.json" <<'PY_EOF'
import json, re, sys
p = sys.argv[1]
with open(p, "r", encoding="utf-8") as f:
    data = json.load(f)

def sanitize_manifest(obj):
    if isinstance(obj, dict):
        for k, v in list(obj.items()):
            if k == "note" and isinstance(v, str) and ("/mnt/pve/" in v or "Synology" in v or "BACBKUP" in v):
                obj[k] = "ISO zatiaľ nie je nahrané; nahraj ISO cez Web Cockpit alebo do /srv/deploy/dropzone/."
            elif k == "source" and isinstance(v, str):
                cleaned = v.replace("Synology NAS", "Lokálne ISO").replace("Lokálny ZFS", "Lokálny katalóg")
                cleaned = re.sub(r"/mnt/pve/[^\s\"')]+", "/srv/deploy/dropzone/", cleaned)
                obj[k] = cleaned
            elif isinstance(v, str) and ("/mnt/pve/" in v or "Synology" in v or "BACBKUP" in v):
                cleaned = v.replace("Synology NAS", "Lokálne ISO").replace("Synology", "Lokálne ISO")
                cleaned = re.sub(r"/mnt/pve/[^\s\"')]+", "/srv/deploy/dropzone/", cleaned)
                obj[k] = cleaned
            else:
                sanitize_manifest(v)
    elif isinstance(obj, list):
        for item in obj:
            sanitize_manifest(item)

sanitize_manifest(data)
with open(p, "w", encoding="utf-8") as f:
    json.dump(data, f, ensure_ascii=False, indent=2)
PY_EOF
    fi

    for forbidden in \
      "${MNT_DATA}/winpe/boot-stock.wim" \
      "${MNT_DATA}/cache/apps/rustdesk-config.toml" \
      "${MNT_DATA}/cache/apps/teamviewer-host.json" \
      "${MNT_DATA}/cache/apps/TeamViewer_Host.msi" \
      "${MNT_DATA}/cache/tftp-backup"; do
      if [[ -e "${forbidden}" ]]; then
        echo "CHYBA: Sanitizácia zlyhala — nájdený zakázaný súbor/priečinok: ${forbidden}" >&2
        exit 1
      fi
    done

    for empty_dir in iso toolbox dropzone .incoming logs; do
      if [[ -n "$(find "${MNT_DATA}/${empty_dir}" -mindepth 1 -maxdepth 1 2>/dev/null)" ]]; then
        echo "CHYBA: Sanitizácia zlyhala — priečinok ${empty_dir} nie je prázdny." >&2
        exit 1
      fi
    done

    if strings "${MNT_DATA}/tftp/"* 2>/dev/null | grep -qE '192\.168\.[0-9]+\.[0-9]+'; then
      echo "CHYBA: Sanitizácia zlyhala — nájdená hardcoded IP v /tftp/." >&2
      exit 1
    fi

    for manifest_file in \
      "${MNT_DATA}/os_catalog_manifest.json" \
      "${MNT_DATA}/cache/apps/manifest.json" \
      "${MNT_DATA}/cache/odt/configuration-sk.xml"; do
      if [[ -f "${manifest_file}" ]] && grep -qE '192\.168\.[0-9]+\.[0-9]+|/mnt/pve/|Synology' "${manifest_file}"; then
        echo "CHYBA: Sanitizácia zlyhala — nájdený interný odkaz v ${manifest_file}." >&2
        exit 1
      fi
    done
    echo "DATA_AUDIT=PASS"
  fi

  chown -R "${MAREL_UID}:${MAREL_GID}" "${MNT_DATA}"
  chmod -R u+rwX,go+rX "${MNT_DATA}"
  sync
  umount "${MNT_DATA}"
  losetup -d "${LOOP_DATA}"
  LOOP_DATA=""

  echo "  -> Konvertujem ${data_raw} -> ${data_vhdx}..."
  rm -f "${data_vhdx}"
  qemu-img convert -p -f raw -O vhdx -o subformat=dynamic "${data_raw}" "${data_vhdx}"
  rm -f "${data_raw}"
}

[[ "${DO_OS}" -eq 1 ]] && build_os_vhdx
[[ "${DO_DATA}" -eq 1 ]] && build_data_vhdx

(
  cd "${OUTPUT_DIR}"
  rm -f SHA256SUMS
  for f in marel-os.vhdx marel-data.vhdx; do
    if [[ -f "$f" ]]; then
      sha256sum "$f" >> SHA256SUMS
    fi
  done
)

echo "[marel-deploy] Hyper-V export dokončený v ${OUTPUT_DIR}:"
ls -lh "${OUTPUT_DIR}"/*.vhdx "${OUTPUT_DIR}/SHA256SUMS" 2>/dev/null || true
