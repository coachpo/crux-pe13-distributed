# Crux PE13: building and installing

Use the `aosp_crux` full non-A/B OTA for Xiaomi Mi 9 Pro 5G (crux) with
stock ABL, the official Crux partition table and standalone TWRP. The OTA
writes only `system`, `vendor`, `boot`, `dtbo` and `vbmeta`. It does not write
`recovery`, replace firmware, change the partition table, or format Data.
Do not use these images on another model.

## Building

- **A (GitHub Actions):** follow the [hosted operation guide](standard-runner-freeze.md).
  The initial OTA release needs the device/fork pins for this product and the
  standalone-TWRP pin described below.
- **B (OrbStack):** follow the [local build guide](../local/README.md). Prepare a
  case-sensitive Ubuntu 22.04 amd64 VM, Python, the Android host tools and
  Btrfs for the managed cache. Get the two locked private snapshot archives or
  matching Git bundles before checking out the tree. A USB object mirror is
  optional. Do not run another Android build concurrently.

For both paths use the exact source manifest, including the lock's kernel and
toolchains. Android's `m otapackage` builds target-files and the signed OTA.
Build A keeps official dexpreopt/profile settings; local B disables them in
its private Rosetta source overlay.

### Create the PE source tree for B

Run from the workspace root with `M=/mnt/mac$PWD` and
`H=$(orb -m cruxbuild printenv HOME)`. Obtain the snapshot assets named in
`config/cloud-source-manifest.json`; their commit, SHA-256, size and extracted
tree must match the lock. A Git bundle with the same commit and tree can be
used if a snapshot cannot be obtained. Do not bypass identity checks.

1. **USB objects (optional).** With the drive attached (`/Volumes/CRUXBK` on the Mac,
   `/mnt/mac/Volumes/CRUXBK` in the VM), extract the googlesource object store
   (about 52 GB; it reads the whole 98 GB package, about 18 minutes):

   ```sh
   orb -m cruxbuild bash -c 'mkdir -p ~/usb-baseline && cd ~/usb-baseline && \
     zstd -dc /mnt/mac/Volumes/CRUXBK/crux-pe13-offline-2026-09-25/crux-pe13-offline-2026-09-25.tar.zst \
     | tar -xf - --wildcards "crux-pe13-offline-2026-09-25/pe13/.repo/project-objects/*"'
   ```

2. **Source map.** [`local/usb-mirror-gitconfig.py`](../local/usb-mirror-gitconfig.py)
   writes one exact URL rewrite per locked project: to the mirror when it holds
   the pinned commit, otherwise to the project's own URL, so moved pins and
   projects the mirror never held come from their original remote:

   ```sh
   orb -m cruxbuild python3 $M/crux-pe13-distributed/local/usb-mirror-gitconfig.py \
     --forks /mnt/mac/Volumes/CRUXBK/pe13-pe-forks \
     --objects $H/usb-baseline/crux-pe13-offline-2026-09-25/pe13/.repo/project-objects \
     > out/usb-mirror.gitconfig
   ```

   Its report lists the projects left on their configured remote and why.

3. **Checkout.** In the VM, with the map applied only to this command:

   ```sh
   orb -m cruxbuild env GIT_CONFIG_GLOBAL=$M/out/usb-mirror.gitconfig \
     python3 $M/crux-pe13-distributed/local/checkout-from-lock.py \
     --snapshot vendor/gms=$M/out/snapshots/<gms asset> \
     --snapshot external/faceunlock=$M/out/snapshots/<faceunlock asset> --jobs 8 > out/checkout.json
   ```

   It exits 0 and its report ends with `"problems": []` (about 5 minutes from the
   USB drive). It checks each snapshot archive's size, SHA-256, recorded commit
   and extracted tree against the lock; the archive has no commit object, so each
   of the two projects gets one local commit with the locked tree. GitHub
   sometimes answers parallel fetches with `could not read Username`; run the
   same command again, it keeps finished projects. Without the USB drive, omit
   `env GIT_CONFIG_GLOBAL=…` and every project comes from its original remote.
   Without the snapshot Releases, pass the bundles instead:
   `--snapshot vendor/gms=/mnt/mac/Volumes/CRUXBK/legacy-sources/vendor_gms.git.bundle
   --snapshot external/faceunlock=/mnt/mac/Volumes/CRUXBK/legacy-sources/external_faceunlock.git.bundle`
   (or the same bundles from Archive.org); commit and tree must match the lock.

4. **Check** that every project sits at its pin with no tracked change (exit 0):

   ```sh
   orb -m cruxbuild python3 $M/crux-pe13-distributed/local/check_local_source.py \
     --tree $H/crux-pe13-offline-2026-09-25/pe13
   ```


## Installing

Verify the OTA against its release checksum and use the standalone
`recovery.img` for this device. The public AOSP testkey checks package
integrity, not the identity of the download's publisher. Check the Release
and source-run provenance independently.

**First install from another system or the former U-Boot route:** back up all
data and confirm that the bootloader is unlocked, the official Crux partition
table is restored, and compatible stock firmware is installed. A phone using
a modified partition table must be restored to the official layout separately
before using this OTA. In stock ABL fastboot, flash the verified standalone
TWRP to `recovery`, then boot TWRP. In TWRP select **Wipe → Format Data**
(this erases user data and resets metadata), then install the OTA from TWRP
Install or ADB Sideload. Do not reboot into an unrelated system between
formatting and installation.

**Later upgrades:** boot the standalone TWRP and install the full OTA without
formatting Data. Keep an independent backup. Do not downgrade the boot
image's OS patch level: Keymaster may reject existing keys. For recovery use
the verified TWRP backups and compatible retained OTA/recovery images, or
restore verified official Crux firmware separately. Host checks on a ZIP
do not establish device acceptance.

## Recovery pin for A

Publish an attested `recovery.img` from the [TWRP project](https://github.com/coachpo/android_device_xiaomi_crux_twrp)
at the PE kernel pin. Fill `config/twrp-recovery.json` with the exact
`release_tag`, asset `name`, integer `bytes` and SHA-256 hex `sha256`. The file
is not a latest-release lookup: missing or mismatched values block publication.
Verify the successful compile/assembly lineage and run read-only release
`preflight` before any manual draft/publish operation.
