# MAREL Deploy („PXE-in-a-Box“)

Lokálny, bezobslužný sieťový inštalátor operačných systémov Windows 10/11, Linuxu a záchranných IT nástrojov cez ProxyDHCP + TFTP + iPXE + Nginx + FastAPI Web Cockpit.

Navrhnutý ako **Zero-Hardcode & Zero-Secrets** riešenie: žiadne natvrdo zapečené IP adresy, žiadne predvyplnené heslá a žiadne pribalené klientske konfigurácie vzdialenej správy.

---

## Rýchla inštalácia jediným príkazom (Debian 12+ / Ubuntu 22.04+ / Proxmox LXC / Hyper-V VM)

```bash
curl -fsSL https://raw.githubusercontent.com/fortezh/marel-deploy-public/main/scripts/bootstrap-install.sh | sudo bash -s -- --with-free-tools
```

Voliteľné prepínače:
- `--with-free-tools` — stiahne bezplatné IT nástroje (MemTest86+, ShredOS, GParted, Clonezilla, SystemRescue, Debian 12 Netinst) a základnú cache bezplatných Windows aplikácií.
- `--with-linux-desktop` — stiahne aj Linux Mint Cinnamon (`live.iso`).
- `--configure-firewall` — automaticky pridá pravidlá `ufw` pre porty `8085/tcp`, `8086/tcp`, `67/udp`, `69/udp`, `4011/udp`.
- `--data-dir /cesta` — vlastný dátový priečinok (predvolene `/srv/deploy`).

---

## Prvé nastavenie po inštalácii

Po dokončení inštalácie otvorte Web Cockpit v prehliadači na `http://<IP-SERVERA>:8085/`.

### 1. Nahratie prvého Windows 10/11 ISO (Linux-native WinPE)
1. Prejdite na kartu **2. Správa ISO & Katalógu**.
2. Nahrajte svoje oficiálne Windows 10 alebo Windows 11 ISO cez chunked uploader (alebo ho nakopírujte do `/srv/deploy/dropzone/`).
3. Kliknite na **Analyzovať / Importovať** a vyberte edície.
4. Ak ešte nemáte pripravený `boot.wim`, **MAREL Deploy automaticky na Linuxe extrahuje Base WinPE** (`boot.wim` Index 1 + `bcd` + `boot.sdi` + `curl.exe`/`tar.exe` z `install.wim`), bez potreby Windows PC alebo ADK.
5. *(Voliteľné)* Pre špeciálne ovládače (Proxmox VirtIO, Intel VMD/RST 11.–14. gen) môžete neskôr zostaviť Gold WinPE na Windows PC cez `scripts/build_gold_winpe.ps1 -ServerIp <IP-SERVERA>`.

### 2. Heslá Windows účtov (Zero-Password)
- Žiadne heslo nie je predvyplnené ani uložené v šablónach.
- Pri vytváraní úlohy nasadenia vo **Web Cockpite** alebo v **`marel-gui.exe`** zadajte vlastné heslo do prázdneho poľa (alebo ho ponechajte prázdne pre účet bez hesla a zapnite *Zmeniť heslo pri 1. prihlásení*).
- Heslá sa po prijatí `install_complete` alebo zrušení úlohy automaticky a nenávratne zmažú zo SQLite aj z `C:\Windows\Panther\`.

### 3. Vlastný RustDesk server (`rustdesk-config.toml`)
- Repozitár neobsahuje žiadny predvolený `rustdesk-config.toml`.
- Ak používate vlastný RustDesk server (`hbbs`/`hbbr`), získajte konfiguračný súbor zo svojho nakonfigurovaného Windows klienta (`%APPDATA%\RustDesk\config\RustDesk2.toml`) alebo vytvorte TOML s vaším `rendezvous_server` a `key` a nahrajte ho v karte **2. Správa ISO & Katalógu → RustDesk vlastná konfigurácia**.

### 4. Vlastný platený TeamViewer Host
- Repozitár neobsahuje `TeamViewer_Host.msi` ani žiadne `CUSTOMCONFIGID` / `ASSIGNMENTID`.
- V *TeamViewer Management Console → Design & Deploy* vytvorte vlastný Host modul, zadajte svoje `CUSTOMCONFIGID` a `ASSIGNMENTID` a nahrajte vlastný `TeamViewer_Host.msi` v karte **2. Správa ISO & Katalógu → TeamViewer Host**.

---

## Inštalácia na platformy, Hyper-V a prenositeľnosť

- Podrobný inštalačný návod pre všetky platformy (Hyper-V Gen 2 / `.vhdx` aj čistá VM, Proxmox VE, VMware Workstation / ESXi, VirtualBox, ProxyDHCP vs. izolovaná VLAN): [docs/INSTALL_PLATFORMS.md](docs/INSTALL_PLATFORMS.md)
- Špecializovaný návod pre Hyper-V (Generation 2 UEFI, External Virtual Switch, vypnutie DHCP Guard, 2-diskový `.vhdx` export): [docs/HYPERV.md](docs/HYPERV.md)
- Prenositeľnosť a obnova: [docs/PORTABILITY.md](docs/PORTABILITY.md)
