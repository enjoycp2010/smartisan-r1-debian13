# Smartisan R1 (`trident`) — Mainline Linux 7.1 + Debian 13 (Trixie) ARM64

Cloud build repository using GitHub Actions.

## What this workflow builds
1. **`linux71-trident-boot.img`**: Mainline Linux 7.1 (`tianshi12127/linux7.1.0-rc1_sdm845_smartisan-r1`, branch `sdm845/7.1-dev`) + `sdm845-smartisan-trident.dtb`, packed as Android boot **v0 / page_size 4096** for `QC_Reference_Phone` ABL.
2. **`debian13-trident-rootfs.tar.zst`**: Clean **Debian 13 (Trixie) ARM64** rootfs with:
   - Kernel modules (`/lib/modules/...`)
   - Smartisan R1 mainline firmware (`tianshi12127/smartisan-r1_mainline-linux-firmware`, including fixed `wlanmdsp.mbn`)
   - OpenSSH, NetworkManager, Python 3, `firmware-atheros`, `firmware-qcom-soc`, Qualcomm helper daemons (`rmtfs`, `tqftpserv`, `pd-mapper`, `qrtr-tools`)
   - Auto-start USB RNDIS Ethernet gadget (`172.16.42.1/24`) for instant SSH over USB
   - Default login: **`debian` / `debian`** (passwordless `sudo`)

## Usage
1. Push this repo to GitHub.
2. Open **Actions** tab → **Build Smartisan R1 Linux 7.1 + Debian 13 ARM64** → **Run workflow**.
3. Wait ~15–25 minutes and download both Artifacts.
4. Flash `debian13-trident-rootfs.tar.zst` into `sda17` (`PARTLABEL=win`, ext4) and `linux71-trident-boot.img` into `boot_a` (keeping `boot_b` as LineageOS Recovery rescue slot!).
