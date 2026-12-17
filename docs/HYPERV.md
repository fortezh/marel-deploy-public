# MAREL Deploy v Hyper-V (Generation 2 UEFI)

Tento návod pokrýva oba podporované spôsoby prevádzky MAREL Deploy na Windows Serveri alebo Windows 10/11 Pro s Hyper-V (návod aj pre Proxmox VE, VMware a VirtualBox nájdete v [docs/INSTALL_PLATFORMS.md](INSTALL_PLATFORMS.md)):
- **Variant 1:** Predpripravený 2-diskový obraz (`marel-os.vhdx` 16 GiB + `marel-data.vhdx` 120 GiB) — nasadenie do 5 minút bez nutnosti sťahovať OS a nástroje.
- **Variant 2:** Čistá Debian 12 / Ubuntu 24.04 VM s 1-príkazovým webovým inštalátorom.

---

## Povinné nastavenia Hyper-V VM (Kritické pre PXE & ProxyDHCP)

1. **Generácia VM:** **Striktne Generation 2 (UEFI)**. (**Generation 1 / Legacy BIOS NIE JE podporovaná**, pretože `marel-os.vhdx` má GPT rozdelenie s 512 MiB FAT32 EFI oddielom `LABEL=EFI`, `grub-efi-amd64` a `shim-signed`.)
2. **Pamäť (RAM):**
   - Minimálne `2048 MB`, odporúčané `4096 MB` (pre rýchlu prácu s veľkými Windows ISO).
   - **Vypnite Dynamic Memory** (ponechajte fixnú RAM).
3. **Procesory:** `2` až `4` vCPU.
4. **Secure Boot (Server VM vs. PXE klienti):**
   - **Na samotnej MAREL Linux VM:** V *Settings → Security* nastavte šablónu **Microsoft UEFI Certificate Authority** (pre Debian/Ubuntu signed shim) alebo Secure Boot vypnite.
   - **Na cieľových PC / testovacích VM bootujúcich cez PXE:** Secure Boot **MUSÍ byť VYPNUTÝ**, pretože vlastný `ipxe.efi` a `wimboot` nie sú podpísané certifikátom Microsoft 3rd Party UEFI CA.
5. **Sieťový adaptér (Najdôležitejší krok):**
   - **Virtual Switch:** Povinne **External Virtual Switch** naviazaný na káblovú Ethernet sieťovú kartu. (*Default Switch*, *Internal* ani *Private* neprenesú L2 UDP broadcasty `DHCPDISCOVER` z firemnej LAN.)
   - **KRITICKÉ — DHCP Guard MUSÍ byť VYPNUTÝ:** V *Network Adapter → Advanced Features* nechajte **Enable DHCP guard** **NEZAŠKRTNUTÉ**. Ak je DHCP Guard zapnutý, Hyper-V ticho zahodí všetky ProxyDHCP odpovede služby `dnsmasq` (UDP 67/4011).
   - **VLAN (voliteľné):** Ak cieľová sieť používa VLAN tagy, zapnite *Enable virtual LAN identification* a zadajte ID klientskej VLAN.

---

## Variant 1: Spustenie 2-diskového balíka (`marel-os.vhdx` + `marel-data.vhdx`)

Exportovaný obraz je **sanitizovaný (Zero-Secrets & Zero-Password)**: neobsahuje žiadne heslá, žiadne tokeny, žiadny `rustdesk-config.toml` ani `TeamViewer_Host.msi`.

1. Skopírujte `marel-os.vhdx` a `marel-data.vhdx` na Hyper-V hostiteľa a overte integritu:
   ```powershell
   Get-FileHash .\marel-os.vhdx, .\marel-data.vhdx -Algorithm SHA256
   ```
2. V **Hyper-V Manageri** vytvorte novú **Generation 2** VM:
   - **SCSI Controller 0, Location 0:** pripojte `marel-os.vhdx` (Boot disk).
   - **SCSI Controller 0, Location 1:** pridajte druhý pevný disk `marel-data.vhdx` (`LABEL=MAREL_DATA`, automaticky sa pripojí do `/srv/deploy`).
   - Pripojte **External Virtual Switch** a overte, že **DHCP Guard je vypnutý**.
3. Spustite VM a otvorte konzolu (*Connect*):
   - **Zero-Password prvé prihlásenie:** Obraz neobsahuje žiadne predvolené heslo (`root` má vypršané prázdne heslo na konzole, pričom SSH zakazuje prázdne heslá cez `PermitEmptyPasswords no` a `PermitRootLogin prohibit-password`). Pri prvom prihlásení ako `root` na lokálnej Hyper-V konzole vás systém vyzve na zadanie **vlastného nového hesla**.
   - **Sieť (prednastavené DHCP):** Rozhrania `en*` / `eth*` používajú `systemd-networkd` s `DHCP=yes` (`/etc/systemd/network/20-wired-dhcp.network`, odporúčaná DHCP rezervácia na routeri). Pridelenú IP adresu zistíte príkazom `ip -4 addr show`.
   - `dnsmasq` pri každom štarte automaticky prispôsobí `dhcp-range` a `dhcp-boot` aktuálnej podsieti pomocou `scripts/marel-sync-network.sh`.
4. Otvorte Web Cockpit na `http://<IP-VM>:8085/` a:
   - v prípade potreby nahrajte vlastný `rustdesk-config.toml` alebo nastavte vlastné TeamViewer Host ID + MSI (karta *2. Správa ISO & Katalógu*),
   - pre každú úlohu nasadenia Windows zadávajte vlastné heslá používateľských účtov priamo vo Web Cockpite alebo v `marel-gui.exe`.

---

## Variant 2: Čistá Linux VM + 1-príkazový webový inštalátor

1. Nainštalujte čistý **Debian 12 (Bookworm)** alebo **Ubuntu 24.04 LTS Server** do Generation 2 VM (dynamický `.vhdx` 64–250 GB, odporúčaný balík `hyperv-daemons`).
2. Spustite inštalátor jediným príkazom:
   ```bash
   curl -fsSL https://raw.githubusercontent.com/fortezh/marel-deploy-public/main/scripts/bootstrap-install.sh | sudo bash -s -- --with-free-tools
   ```
3. Otvorte `http://<IP-VM>:8085/`, prejdite na kartu **2. Správa ISO & Katalógu** a nahrajte oficiálne Windows 10/11 ISO — **Linux-native WinPE extraktor** z neho automaticky pripraví `boot.wim`, `bcd` a `boot.sdi` bez potreby Windows PC alebo ADK.

---

## Sieťové poznámky pre firemnú LAN

- **Switch DHCP Snooping:** Na manažovateľných switch-och s aktívnym DHCP Snoopingom označte uplink port Hyper-V servera ako *trusted* (alebo povoľte ProxyDHCP odpovede), inak switch zahodí ponuku na porte UDP 67/4011.
- **Viacero VLAN / L3 routing:** ProxyDHCP funguje cez L2 broadcast. VM musí byť v tej istej VLAN ako cieľové PC, prípadne musí router posielať `ip helper-address` (DHCP relay) aj na IP adresu MAREL VM.

---

## Testovanie PXE klienta na tom istom Hyper-V hostiteľovi

1. Vytvorte novú **Generation 2** testovaciu VM (`4096 MB` fixnej RAM, `2–4` vCPU, `64 GB+` disk; pre Windows 11 zapnite aj **TPM**).
2. V *Settings → Security* **VYPNITE Secure Boot** (*Enable Secure Boot* nezaškrtnuté), pretože `ipxe.efi` a `wimboot` nie sú podpísané Microsoft 3rd Party UEFI CA.
3. V *Settings → Firmware* posuňte **Network Adapter na 1. miesto** v *Boot Order*.
4. Pripojte testovaciu VM na **rovnaký External Virtual Switch** (a prípadnú VLAN) ako MAREL Deploy server VM.

Pre ostatné platformy (Proxmox VE, VMware Workstation / ESXi, VirtualBox) a režim izolovanej VLAN bez DHCP pozri [docs/INSTALL_PLATFORMS.md](INSTALL_PLATFORMS.md).
