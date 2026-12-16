# MAREL Deploy — Prenositeľnosť a Obnova („PXE-in-a-Box“)

Systém `marel-deploy` je navrhnutý ako plne prenositeľný sieťový inštalátor bez natvrdo zapečených IP adries, hesiel alebo klientskych tajomstiev:
- **Zero-Hardcode iPXE:** `config/ipxe/embed.ipxe` zisťuje server dynamicky cez `${proxydhcp/next-server}` / `${next-server}` a pri zlyhaní korektne ukončí PXE (`exit 1`).
- **Auto-adaptácia siete (`dnsmasq`):** Drop-in `/etc/systemd/system/dnsmasq.service.d/marel-sync.conf` pred každým štartom spustí `scripts/marel-sync-network.sh`, ktorý zistí aktívne rozhranie, IP a podsieť a aktualizuje `/etc/dnsmasq.d/marel-deploy.conf`.
- **Linux-native Base WinPE:** Pri importe prvého Windows 10/11 ISO cez Web Cockpit (alebo cez `scripts/extract_winpe_from_iso.py`) modul `winpe_builder.py` automaticky extrahuje čistý WinPE Index 1 (`boot.wim`), `bcd`, `boot.sdi` a vloží `curl.exe`, `tar.exe` + `archiveint.dll` z `install.wim`/`install.esd` bez potreby Windows PC alebo ADK.

---

## Variant 1: 1-príkazová webová inštalácia na čistý Debian 12 / Ubuntu 24.04

```bash
curl -fsSL https://raw.githubusercontent.com/fortezh/marel-deploy-public/main/scripts/bootstrap-install.sh | sudo bash -s -- --with-free-tools
```

Podporované prepínače inštalátora (`scripts/install.sh`):
- `--with-free-tools`: stiahne bezplatné IT nástroje (`MemTest86+`, `ShredOS`, `GParted`, `Clonezilla`, `SystemRescue`, `Debian 12 Netinst`) a základnú cache bezplatných Windows aplikácií (`--core-only`).
- `--with-linux-desktop`: pridá `Linux Mint Cinnamon` (`live.iso`).
- `--configure-firewall`: ak je aktívny `ufw`, automaticky povolí porty `8085/tcp`, `8086/tcp`, `67/udp`, `69/udp`, `4011/udp`.
- `--data-dir <cesta>`: vlastné úložisko pre dáta (napr. `/mnt/nvme-deploy`).

Inštalátor stiahne zostavené binárky (`ipxe.efi`, `snponly.efi`, `undionly.kpxe`, `wimboot`, `marel-gui.exe`) z GitHub Releases a povinne overí ich `sha256sum -c SHA256SUMS`.

---

## Variant 2: Hyper-V 2-diskový export (`scripts/export_hyperv_vhdx.sh`)

Pre rýchle offline nasadenie na Hyper-V hostiteľoch (Generation 2 UEFI) pozri [docs/HYPERV.md](HYPERV.md). Exportovaný balík vzniká príkazom:

```bash
sudo bash scripts/export_hyperv_vhdx.sh \
  --sanitize \
  --source-data /srv/deploy \
  --output-dir /tmp/marel-export \
  --os-template /path/to/debian-12-rootfs.tar.zst
```

---

## Variant 3: Presun existujúcej inštancie alebo externý disk

1. Pripojte existujúci dátový disk (napr. `/mnt/nvme-deploy`).
2. Spustite `sudo bash /opt/marel-deploy/scripts/install.sh --data-dir /mnt/nvme-deploy`.
3. Overte stav služieb:
   ```bash
   systemctl status marel-deploy nginx dnsmasq
   curl -s http://127.0.0.1:8085/health | python3 -m json.tool
   curl -s http://127.0.0.1:8085/boot.ipxe?mac=aa:bb:cc:dd:ee:01 | head -n 15
   ```
