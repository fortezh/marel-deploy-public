#!/usr/bin/env bash
set -euo pipefail

# MAREL Deploy ("PXE-in-a-Box") — One-Command Web Bootstrapper
# Usage:
#   curl -fsSL https://raw.githubusercontent.com/fortezh/marel-deploy-public/main/scripts/bootstrap-install.sh | sudo bash -s -- --with-free-tools

REPO_URL="${MAREL_REPO_URL:-https://github.com/fortezh/marel-deploy-public.git}"
REPO_REF="${MAREL_REPO_REF:-main}"
APP_DIR="/opt/marel-deploy"

if [[ "${EUID}" -ne 0 ]]; then
  echo "CHYBA: Spusti bootstrap ako root (napr. cez | sudo bash -s -- --with-free-tools)." >&2
  exit 1
fi

if [[ -f /etc/os-release ]]; then
  # shellcheck disable=SC1091
  source /etc/os-release
  case "${ID:-}" in
    debian|ubuntu)
      ;;
    *)
      echo "UPOZORNENIE: Nepodporovaná distribúcia '${ID:-unknown}' (odporúčaný Debian 12+ alebo Ubuntu 22.04+)." >&2
      ;;
  esac
fi

# Check free disk space on / (at least 4 GB recommended, 8 GB if --with-free-tools)
avail_kb="$(df -Pk / | awk 'NR==2{print $4}')"
if [[ -n "${avail_kb}" && "${avail_kb}" -lt 2097152 ]]; then
  echo "UPOZORNENIE: Málo voľného miesta na / ($((avail_kb / 1024)) MB)." >&2
fi

# Port collision check
for port in 8085 8086 67 69 4011; do
  if ss -H -tulnp 2>/dev/null | grep -qE ":${port}\b"; then
    echo "INFO: Port ${port} je už obsadený (môže ísť o existujúci marel-deploy/dnsmasq/nginx)."
  fi
done

export DEBIAN_FRONTEND=noninteractive
if ! command -v git >/dev/null 2>&1 || ! command -v curl >/dev/null 2>&1; then
  timeout 180 apt-get update
  timeout 180 apt-get install -y git curl ca-certificates
fi

if [[ -d "${APP_DIR}/.git" ]]; then
  echo "[marel-deploy] Aktualizujem repozitár v ${APP_DIR} (${REPO_REF})..."
  git -C "${APP_DIR}" fetch --all --tags --prune
  git -C "${APP_DIR}" checkout -f "${REPO_REF}"
  git -C "${APP_DIR}" pull --ff-only origin "${REPO_REF}" || true
else
  if [[ -d "${APP_DIR}" && -n "$(ls -A "${APP_DIR}" 2>/dev/null || true)" ]]; then
    echo "[marel-deploy] Zálohujem existujúci ${APP_DIR} pred klonovaním..."
    mv "${APP_DIR}" "${APP_DIR}.bak.$(date +%Y%m%d%H%M%S)"
  fi
  echo "[marel-deploy] Klonujem ${REPO_URL} (${REPO_REF}) -> ${APP_DIR}..."
  git clone --branch "${REPO_REF}" --depth 1 "${REPO_URL}" "${APP_DIR}"
fi

chmod +x "${APP_DIR}/scripts/"*.sh "${APP_DIR}/scripts/"*.py 2>/dev/null || true
exec bash "${APP_DIR}/scripts/install.sh" --app-dir "${APP_DIR}" "$@"
