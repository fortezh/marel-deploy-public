# MAREL Deploy — Inštalačný návod pre virtualizačné platformy

Tento sprievodca popisuje nasadenie **MAREL Deploy („PXE-in-a-Box“)** na najpoužívanejších virtualizačných platformách (**Microsoft Hyper-V**, **Proxmox VE**, **VMware Workstation / ESXi** a **Oracle VirtualBox**) vrátane správnej sieťovej konfigurácie pre PXE a ProxyDHCP.

Podrobný prehľad prenositeľnosti a obnovy nájdete aj v [docs/PORTABILITY.md](PORTABILITY.md) a samostatný prehľad pre Hyper-V v [docs/HYPERV.md](HYPERV.md).

---

## 1. Sieťová architektúra a požiadavky (platí pre všetky platformy)

### External Virtual Switch / Bridge vs. NAT
Pre sieťové zavádzanie (PXE) **vždy** pripojte serverovú VM aj cieľové počítače cez **External Virtual Switch** (Hyper-V) alebo **Bridged** sieť (Proxmox `vmbr0`, VMware Bridged, VirtualBox Bridged Adapter) naviazanú na **káblovú Ethernet kartu**.

- **Nepoužívajte NAT, Hyper-V Default Switch, Internal ani Host-Only:** tieto režimy odfiltrujú L2 UDP broadcasty (`DHCPDISCOVER`) z fyzickej siete alebo izolujú klienta za NAT bez priameho L2 spojenia na `dnsmasq` / `TFTP`.
- **Nepoužívajte Wi-Fi adaptér ako bridge:** väčšina Wi-Fi kariet nepodporuje spoľahlivý L2 bridging viacerých MAC adries ani natívny PXE boot.

### ProxyDHCP (predvolené, odporúčané) vs. plný DHCP v izolovanej VLAN
- **Režim ProxyDHCP (predvolený a odporúčaný):** `marel-deploy` spúšťa `dnsmasq` s `port=0` (vypnuté DNS) a `dhcp-range=<SUBNET>,proxy`. Pri každom štarte služby skript `/opt/marel-deploy/scripts/marel-sync-network.sh` (cez `/etc/systemd/system/dnsmasq.service.d/marel-sync.conf`) automaticky zistí aktívne rozhranie, IP adresu a podsieť. V režime ProxyDHCP server **nikdy neprenajíma IP adresy** — odpovedá iba s PXE boot parametrami, takže bezpečne koexistuje s existujúcim firemným/routerovým DHCP serverom.
- **Izolovaná servisná VLAN bez existujúceho DHCP servera:**
  - *Odporúčané riešenie:* Zapnite štandardný DHCP server pre túto VLAN na routeri alebo L3 switchi a nechajte MAREL Deploy v predvolenom režime ProxyDHCP.
  - *Alternatíva pre izolované laboratórium bez DHCP:* Upravte/vypnite systemd drop-in `/etc/systemd/system/dnsmasq.service.d/marel-sync.conf` a nastavte vlastný `dhcp-range` v `/etc/dnsmasq.d/marel-deploy.conf`. **Nikdy nespúšťajte druhý plný DHCP server v produkčnej LAN s existujúcim DHCP serverom.**

### Povinné sieťové porty
| Port / Protokol | Služba | Účel |
|---|---|---|
| `8085/tcp` | FastAPI + Uvicorn | Web Cockpit, REST API, dynamický `/boot.ipxe` a `autounattend.xml` |
| `8086/tcp` | Nginx | Vysokorýchlostný HTTP prenos `boot.wim`, `install.wim`, Linux ISO a aplikácií |
| `67/udp` | `dnsmasq` | ProxyDHCP príjem/odpoveď (`DHCPDISCOVER` / `DHCPOFFER`) |
| `69/udp` | `dnsmasq` TFTP | Počiatočné stiahnutie `ipxe.efi` / `undionly.kpxe` |
| `4011/udp` | `dnsmasq` PXE | ProxyDHCP PXE odpoveď pre klientov po získaní IP adresy |

### Firemná sieť (DHCP Snooping a L3 VLAN routing)
- **DHCP Snooping na manažovateľných switch-och:** Označte uplink port hypervízora (alebo port VM) ako **Trusted**, inak switch zablokuje ProxyDHCP odpovede z portu `67/udp` / `4011/udp`.
- **Viacero VLAN (L3 routing):** ProxyDHCP pracuje cez L2 broadcast. Najjednoduchšie je umiestniť MAREL Deploy do rovnakej VLAN ako cieľové stanice (alebo mu pridať VLAN tag). Pri L3 oddelení nastavte na routeri `ip helper-address` / DHCP Relay tak, aby smeroval požiadavky na hlavný DHCP server **aj** na IP adresu MAREL Deploy.

---

## 2. Microsoft Hyper-V (prioritná platforma)

### Povinné nastavenia Hyper-V VM
| Parameter | Nastavenie pre MAREL Deploy server VM | Poznámka |
|---|---|---|
| **Generácia VM** | **Generation 2 (UEFI)** | **Generation 1 (Legacy BIOS) NIE JE podporovaná** pre hotový `.vhdx` obraz (obsahuje GPT + 512 MiB FAT32 ESP `LABEL=EFI` + `grub-efi-amd64` + `shim-signed`). |
| **Pamäť (RAM)** | Min. `2048 MB`, odporúčané `4096 MB` | **Vypnite Dynamic Memory** (nechajte fixnú RAM). |
| **Procesor** | `2` až `4` vCPU | Viac jadier zrýchli extrakciu `.wim`/`.iso` cez `7z` a `wimtools`. |
| **Secure Boot (server VM)** | Šablóna **Microsoft UEFI Certificate Authority** (alebo **Vypnuté**) | Predvolená šablóna *Microsoft Windows* zablokuje Debian `shim-signed`. |
| **Sieťový adaptér** | **External Virtual Switch** (káblová Ethernet NIC) | Nepoužívajte *Default Switch*, *Internal* ani *Private*. |
| **DHCP Guard** | **VYPNUTÝ** (*Enable DHCP guard* **nezaškrtnuté**) | **Kritické:** Zapnutý DHCP Guard v *Network Adapter → Advanced Features* ticho zahodí ProxyDHCP odpovede z `dnsmasq` (`67/udp`, `4011/udp`). |

### Možnosť A: Import hotového 2-diskového `.vhdx` balíka
Predpripravený export pozostáva z dvoch dynamických VHDX diskov (sanitizovaných v režime Zero-Secrets & Zero-Password):
- `marel-os.vhdx` (virtuálna veľkosť `16 GiB`, Debian 12 UEFI + `hyperv-daemons` + `/opt/marel-deploy` + `nginx` + `dnsmasq` + `marel-deploy.service`)
- `marel-data.vhdx` (virtuálna veľkosť `120 GiB`, `ext4` s `LABEL=MAREL_DATA`, automaticky pripojený do `/srv/deploy` cez `/etc/fstab` s voľbou `nofail`)

1. Skopírujte `marel-os.vhdx`, `marel-data.vhdx` a `SHA256SUMS` na Hyper-V hostiteľa a overte integritu:
   ```powershell
   Get-FileHash .\marel-os.vhdx, .\marel-data.vhdx -Algorithm SHA256
   ```
2. V **Hyper-V Manageri** vytvorte novú **Generation 2** VM:
   - **SCSI Controller 0, Location 0:** pripojte `marel-os.vhdx` (bootovací disk).
   - **SCSI Controller 0, Location 1:** pridajte druhý pevný disk `marel-data.vhdx`.
   - Nastavte fixnú RAM (`4096 MB`, Dynamic Memory OFF), `2–4` vCPU, Secure Boot na *Microsoft UEFI Certificate Authority* (alebo OFF), **External Virtual Switch** a overte **vypnutý DHCP Guard**.
3. Spustite VM a pripojte sa cez lokálnu Hyper-V konzolu (*Connect*):
   - **Prvé prihlásenie (Zero-Password):** Obraz neobsahuje žiadne predvolené heslo. Účet `root` má vypršané prázdne heslo na lokálnej konzole (`passwd -d root` + `chage -d 0 root`), zatiaľ čo SSH má zakázané prázdne heslá (`PermitEmptyPasswords no`, `PermitRootLogin prohibit-password`) a SSH host kľúče aj `/etc/machine-id` sa vygenerujú nanovo pri prvom štarte. Prihláste sa ako `root` na konzole a okamžite zadajte **vlastné nové heslo**.
   - **Sieť a IP adresa:** Rozhrania `en*` / `eth*` sú prednastavené na **DHCP** cez `systemd-networkd` (`/etc/systemd/network/20-wired-dhcp.network` + `systemd-resolved`). IP adresu zistíte príkazom `ip -4 addr show`. Pre produkciu odporúčame nastaviť na routeri DHCP rezerváciu alebo prepnúť `20-wired-dhcp.network` na statickú IP.
4. Otvorte Web Cockpit na `http://<IP-VM>:8085/` a na karte **2. Správa ISO & Katalógu** nahrajte svoje Windows 10/11 ISO (prípadne vlastný `rustdesk-config.toml` alebo TeamViewer Host MSI/ID).

### Možnosť B: Čistá Linux VM + one-liner inštalátor
1. Vytvorte **Generation 2** VM (`4096 MB` fixnej RAM, `2–4` vCPU, dynamický `.vhdx` disk `64–250 GB`, Secure Boot šablóna *Microsoft UEFI Certificate Authority* alebo OFF, External Virtual Switch, DHCP Guard OFF).
2. Nainštalujte čistý **Debian 12 (Bookworm)** alebo **Ubuntu Server 24.04 LTS** (na Debiane odporúčame balík `hyperv-daemons`, na Ubuntu `linux-cloud-tools-virtual`).
3. Spustite inštalátor (na minimálnom Debiane bez `sudo` sa najprv prihláste ako `root` a prípadne nainštalujte `curl`):
   ```bash
   curl -fsSL https://raw.githubusercontent.com/fortezh/marel-deploy-public/main/scripts/bootstrap-install.sh | sudo bash -s -- --with-free-tools
   ```
   - Na Ubuntu so zapnutým `ufw` pridajte `--configure-firewall` (povolí porty `8085/tcp`, `8086/tcp`, `67/udp`, `69/udp`, `4011/udp`).
   - Ďalšie prepínače: `--with-linux-desktop`, `--data-dir /cesta`.
4. Po skončení otvorte `http://<IP-VM>:8085/`, prejdite na kartu **2. Správa ISO & Katalógu** a nahrajte oficiálne Windows 10/11 ISO — **Linux-native WinPE extraktor** z neho automaticky pripraví `boot.wim`, `bcd` a `boot.sdi` bez potreby Windows PC alebo ADK.

### Testovanie PXE klienta na tom istom Hyper-V hostiteľovi
Na testovacej VM, ktorú chcete bootovať zo siete cez MAREL Deploy:
1. Vytvorte novú **Generation 2** VM (`4096 MB` fixnej RAM, `2–4` vCPU, `64 GB+` disk; pre Windows 11 zapnite v *Security* aj **TPM**).
2. **Secure Boot MUSÍ byť VYPNUTÝ** (*Settings → Security → Enable Secure Boot* odškrtnuté), pretože `ipxe.efi` a `wimboot` nie sú podpísané certifikátom Microsoft 3rd Party UEFI CA.
3. V *Settings → Firmware* posuňte **Network Adapter na 1. miesto** v poradí zavádzania (*Boot Order*).
4. Pripojte ju na **rovnaký External Virtual Switch** (a rovnakú VLAN, ak ju používate) ako MAREL Deploy server VM.

---

## 3. Proxmox VE

1. **Nový LXC kontajner (odporúčané) alebo KVM VM:**
   - **LXC kontajner (unprivileged plne podporované):** šablóna **Debian 12** alebo **Ubuntu 24.04**, `2–4` CPU jadrá, `2048–4096 MiB` RAM, koreňový disk `64–250 GB` (alebo samostatný mount point pripojený do `/srv/deploy`), sieťový bridge **`vmbr0`** (DHCP alebo statická IP). Nevyžaduje `nesting=1` pre `mount -o loop`, pretože extrakcia ISO beží cez `7z` a `wimtools`.
   - **KVM VM:** Debian 12 / Ubuntu 24.04, `VirtIO` sieťový adaptér na **`vmbr0`**, `64–250 GB` disk.
2. Vnútri kontajnera alebo VM spustite one-liner inštalátor:
   ```bash
   curl -fsSL https://raw.githubusercontent.com/fortezh/marel-deploy-public/main/scripts/bootstrap-install.sh | sudo bash -s -- --with-free-tools
   ```
3. Ak máte zapnutý **Proxmox Firewall** na úrovni uzla alebo hosťa, povoľte prichádzajúce porty `8085/tcp`, `8086/tcp`, `67/udp`, `69/udp`, `4011/udp`.
4. **Testovacia PXE VM na Proxmox VE:** OVMF (UEFI) BIOS, `q35` machine, `VirtIO` disk + sieť na `vmbr0`, vypnutý Secure Boot (v OVMF menu alebo bez pre-enrolled keys), `net0` na 1. mieste v *Options → Boot Order*.

---

## 4. VMware Workstation a VMware ESXi

### VMware Workstation / Fusion
1. Vytvorte VM s **Debian 12** alebo **Ubuntu Server 24.04 LTS** (`2–4` vCPU, `4096 MB` RAM, `64–250 GB` disk).
2. V *Network Adapter* vyberte **Bridged: Connected directly to the physical network** (vo *Virtual Network Editor* priraďte `VMnet0` natvrdo na **káblovú Ethernet kartu**, nie automaticky na Wi-Fi). Nepoužívajte NAT ani Host-Only.
3. Nainštalujte MAREL Deploy cez one-liner:
   ```bash
   curl -fsSL https://raw.githubusercontent.com/fortezh/marel-deploy-public/main/scripts/bootstrap-install.sh | sudo bash -s -- --with-free-tools
   ```
4. **Testovacia PXE VM:** nastavte **UEFI** firmware s vypnutým Secure Bootom, sieť **Bridged** na rovnaký adaptér a pri štarte stlačte `Esc` / `F12` pre sieťový boot.

### VMware ESXi
1. Vytvorte Linux VM (Debian 12 / Ubuntu 24.04, adaptér `VMXNET3` pripojený do príslušnej LAN Port Group) a spustite rovnaký one-liner inštalátor.
2. **Dôležitá poznámka k vSwitch / Port Group Security Policy:** Ak sa ProxyDHCP broadcasty alebo odpovede medzi ESXi VM a klientmi strácajú (najmä pri vnorenom testovaní PXE VM na tom istom vSwitch-i), otvorte *Networking → Port groups → Edit settings → Security* na vyhradenej servisnej Port Group a povoľte **Promiscuous Mode: Accept** (odporúčame zapnúť len na dedikovanej deploy Port Group, nie globálne na produkčnom vSwitch-i).

---

## 5. Oracle VirtualBox

1. Vytvorte VM s **Debian 12** alebo **Ubuntu Server 24.04 LTS** (`2–4` CPU, `4096 MB` RAM, `64–250 GB` VDI/VHD).
2. V *Settings → Network → Adapter 1*:
   - **Attached to:** **Bridged Adapter**
   - **Name:** vyberte fyzickú **káblovú Ethernet kartu**
   - **Adapter Type:** `Paravirtualized Network (virtio-net)` alebo `Intel PRO/1000 MT Desktop`
   - **Promiscuous Mode:** nastavte **Allow All** (alebo minimálne **Allow VMs**, ak testujete PXE klienta ako druhú VM na tom istom hostiteľovi)
3. Nainštalujte MAREL Deploy cez one-liner:
   ```bash
   curl -fsSL https://raw.githubusercontent.com/fortezh/marel-deploy-public/main/scripts/bootstrap-install.sh | sudo bash -s -- --with-free-tools
   ```
4. **Testovacia PXE VM vo VirtualBoxe:** odporúčame zapnúť **Enable EFI** (*System → Motherboard*) s vypnutým Secure Bootom a posunúť **Network** na prvé miesto v *Boot Order*. (Pre Legacy BIOS Intel PXE ROM na VirtualBoxe je potrebný Oracle VirtualBox Extension Pack.)

---

## 6. Rýchle overenie po inštalácii

Po spustení `.vhdx` obrazu alebo dokončení `bootstrap-install.sh` overte stav služieb priamo v termináli VM/kontajnera:

```bash
systemctl status marel-deploy nginx dnsmasq --no-pager
curl -s http://127.0.0.1:8085/health | python3 -m json.tool
curl -s "http://127.0.0.1:8085/boot.ipxe?mac=aa:bb:cc:dd:ee:01" | head -n 15
```

Pri riešení problémov so sieťovým bootom sledujte ProxyDHCP a TFTP požiadavky v reálnom čase:

```bash
sudo journalctl -u dnsmasq -n 40 --no-pager
```
