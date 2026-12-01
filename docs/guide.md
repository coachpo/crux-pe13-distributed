# Crux PE13: building and installing

This guide is for anyone with a Xiaomi Mi 9 Pro 5G (crux) who wants to build
this PixelExperience 13 port (`aosp_crux-userdebug`), its U-Boot and its install
TWRP locally, and install them. The local path (path B) starts from an Apple
Silicon Mac, the GitHub repositories and, if you have it, the `CRUXBK` USB source
mirror; it needs no output of the GitHub Actions chain (path A). Your build
differs from the maintainer's in three places only: your own install signing
key, the install TWRP you derive with your public key, and your build numbers.
The pipeline internals are in the [repository README](../README.md) and the
[operation guide](standard-runner-freeze.md); the exact tool options are in
[`local/README.md`](../local/README.md).

Versions are not repeated here: the source lock is
[`config/cloud-source-manifest.json`](../config/cloud-source-manifest.json), and
every ROM ZIP names its own build, fingerprint and accepted install TWRP profile
in the `README.txt` it carries.

## Before you start

- **This is a development build** (`aosp_crux-userdebug`). ADB is on by default
  without RSA host authentication: any computer on USB gets a root shell. Do not
  use it on a phone that holds personal data.
- **No rescue is provided.** This guide covers building, the first install,
  updates and rollback. Going back to MIUI, recovering a phone that no longer
  reaches its bootloader, or any EDL procedure is outside its scope.
- **Every install is a clean install.** It formats the PE data and metadata
  volumes; there is no data-preserving update.
- The bootloader must be unlocked the official way.
- Before the first install, back up this phone's own partitions (first install,
  step 4). They hold the baseband EFS (IMEI) and calibration data, and nothing
  else can restore them.

## What gets installed

ABL, the phone's own bootloader, only starts the `boot` and `recovery`
partitions, so both hold a U-Boot:

- **Boot U-Boot** (`boot`): starts PE on a normal power-on and supplies the ABL
  device identity to it.
- **Recovery container U-Boot** (`recovery`): reached with `reboot recovery`. It
  lands a staged install and offers a fastboot that boots the install TWRP.
- **Install TWRP**: runs only in RAM, never written to a partition. Its PID 1
  storage guard leaves only the four PE partitions writable. On a LUN0 table it
  does not recognise (such as the official MIUI table) it makes every UFS block
  device read-only and the installer refuses to run; adb still works, so the
  table can be read and partitions backed up. It holds the public half of an
  install key and installs only ZIPs signed with that key.
- **PE ROM**: a signed `crux-install/1` ZIP that writes `pesystem` and `pevendor`
  and stages two FITs that the container lands into `cache`.

PE needs its own partitions (`pemetadata`, `pesystem`, `pevendor`,
`peuserdata`) on LUN0. The first install rewrites the official LUN0 table once:
MIUI's `cust` entry is removed, `vendor`, `system` and `userdata` become 16 MiB
name stubs, and the PE partitions take the rest of the disk. MIUI no longer
boots afterwards.

The order below is: prepare the hosts, build the source tree, build PE, make
your key, build U-Boot, build the TWRP FIT and derive the install TWRP, package
and sign, install. Packaging comes after the derivation because a ZIP names the
install TWRP profile it accepts.

## Sources

The lock pins 1,170 projects by commit (the counts are those of the
2026-12-01 lock; the nightly moves pins).

| Projects | Where they come from |
| --- | --- |
| 219 `github.com/PixelExperience` and 937 googlesource projects | the `CRUXBK` USB mirror (taken from the original remotes on 2026-09-25): full bare mirrors in `pe13-pe-forks/<name>.git`, and a shallow object store in the baseline package `crux-pe13-offline-2026-09-25/crux-pe13-offline-2026-09-25.tar.zst` (`pe13/.repo/project-objects/`). Without the drive, from their original remotes |
| the 10 coachpo projects (`device_xiaomi_crux`, `vendor_xiaomi_crux`, `kernel_xiaomi_crux`, `crux-pe13-{art,recovery,frameworks-base,caf-display,adb,system-core,vendor-aosp}`), `PixelExperience/hardware_xiaomi`, `gitlab.com/jjpprrrr/prelude-clang`, and every project whose pin moved after the mirror was made | their original remotes |
| `vendor/gms`, `external/faceunlock` | the private snapshot Releases named by the lock (`git archive` of the locked commit). Without access to them, the original PixelExperience GitLab bundles: `legacy-sources/` on the USB drive, or Archive.org `gitlab.pixelexperience.org_bundles_20240412`. Commit and tree must match the lock either way |

Everything else is public: the three tool repositories, the U-Boot upstream tag
`v2026.10-rc5`, the cross toolchain that `crux-uboot/tools/crux/build-images.sh`
downloads from `cdn.kernel.org` (checked against its SHA-256), the 251 TWRP
projects of `manifests/crux-twrp.xml` in the TWRP repository, Homebrew, PyPI
(`pyserial`), the Ubuntu archive, the `repo` launcher, and the official MIUI
fastboot package for `vbmeta.img`.

## Building

### 1. Prepare the hosts

**Mac** (Apple Silicon) with Homebrew, OrbStack, Android platform-tools and
`gh` (signed in to an account that can read the snapshot repositories, if you
use them):

```sh
brew install make openssl@3 pkgconf dtc zstd gh
brew install messense/macos-cross-toolchains/aarch64-unknown-linux-gnu
python3 -m venv ~/.venvs/crux-local
mkdir -p ~/crux/out && cd ~/crux
git clone https://github.com/coachpo/crux-pe13-distributed.git
git clone https://github.com/coachpo/crux-uboot.git
git clone https://github.com/coachpo/android_device_xiaomi_crux_twrp.git twrp-crux
git -C crux-uboot fetch --no-tags https://github.com/u-boot/u-boot.git tag v2026.10-rc5
~/.venvs/crux-local/bin/pip install -r crux-pe13-distributed/local/requirements.txt
```

`git -C crux-uboot rev-parse v2026.10-rc5` must print
`e2d69a8dfecf34a178e049621c9e61c6c54b301c`. All commands below run from this
workspace root; `out/` holds outputs only and is never a build input. Then build
the Mac-native `mkimage` (the Linux one does not run on macOS) with the commands
of [Mac packaging tools](../local/README.md#mac-packaging-tools); its last
command prints `mkimage version 2026.10-rc5-…`.

**VM**: an OrbStack Ubuntu 22.04 amd64 machine named `cruxbuild` (the build
script checks the name), about 48 GiB of memory (`memory_mib` 49152 in
`orbctl config show`; restart the Mac after changing it), a Btrfs root
(`orb -m cruxbuild stat -f -c %T ~` prints `btrfs`), passwordless `sudo -n`, and
about 400 GB free for the PE tree, its build cache, the extracted USB objects
and the TWRP tree. A native x86_64 Ubuntu host is neither supported nor tested.

```sh
orb create -a amd64 ubuntu:jammy cruxbuild
```

In the VM (`orb -m cruxbuild`):

```sh
sudo apt-get update
sudo apt-get install -y git-core gnupg flex bison build-essential zip unzip curl zlib1g-dev \
  libc6-dev-i386 libncurses5-dev x11proto-core-dev libx11-dev lib32z1-dev libgl1-mesa-dev \
  libxml2-utils xsltproc fontconfig rsync python3 python3-pip zstd bc libssl-dev libelf-dev \
  cpio lz4 xz-utils bzip2 python-is-python3 libncurses5 libtinfo5 \
  libgnutls28-dev python3-dev python3-pyelftools python3-setuptools swig uuid-dev \
  gperf lib32ncurses-dev liblz4-tool lzop device-tree-compiler u-boot-tools
mkdir -p ~/bin && curl -fL https://storage.googleapis.com/git-repo-downloads/repo -o ~/bin/repo && chmod +x ~/bin/repo
sudo install -d -o "$USER" -g "$USER" /srv/crux/crux-pe13-offline-2026-09-25/pe13 \
  /srv/crux/crux-kernel-cepheus /srv/crux/android-out
```

The three `/srv/crux` directories stay empty; the build mounts its views there.
Back on the Mac, set in every new terminal:

```sh
M=/mnt/mac$PWD H=$(orb -m cruxbuild printenv HOME)
```

### 2. Build the PE source tree

1. **Snapshots.** Print the download commands from the lock and run them:

   ```sh
   python3 - <<'PY'
   import json
   lock = json.load(open("crux-pe13-distributed/config/cloud-source-manifest.json"))
   for p in lock["projects"]:
       s = p.get("release_snapshot")
       if s:
           print(f"gh release download {s['tag']} -R {s['repository']} -p {s['asset_name']} -D out/snapshots")
   PY
   ```

   Two `.tar.gz` files land in `out/snapshots/`. Without access, use the bundles
   in step 4.

2. **USB objects.** With the drive attached (`/Volumes/CRUXBK` on the Mac,
   `/mnt/mac/Volumes/CRUXBK` in the VM), extract the googlesource object store
   (about 52 GB; it reads the whole 98 GB package, about 18 minutes):

   ```sh
   orb -m cruxbuild bash -c 'mkdir -p ~/usb-baseline && cd ~/usb-baseline && \
     zstd -dc /mnt/mac/Volumes/CRUXBK/crux-pe13-offline-2026-09-25/crux-pe13-offline-2026-09-25.tar.zst \
     | tar -xf - --wildcards "crux-pe13-offline-2026-09-25/pe13/.repo/project-objects/*"'
   ```

3. **Source map.** [`local/usb-mirror-gitconfig.py`](../local/usb-mirror-gitconfig.py)
   writes one exact URL rewrite per locked project: to the mirror when it holds
   the pinned commit, otherwise to the project's own URL, so moved pins and
   projects the mirror never held come from their original remote:

   ```sh
   orb -m cruxbuild python3 $M/crux-pe13-distributed/local/usb-mirror-gitconfig.py \
     --forks /mnt/mac/Volumes/CRUXBK/pe13-pe-forks \
     --objects $H/usb-baseline/crux-pe13-offline-2026-09-25/pe13/.repo/project-objects \
     > out/usb-mirror.gitconfig
   ```

   Its report on stderr lists `from_mirror` (1,156 with the 2026-12-01 lock) and
   every project left on its remote with the reason (`not in mirror` or `pin not
   in mirror`). The two snapshot projects appear there too; they come from step 1.

4. **Checkout.** In the VM, with the map applied only to this command:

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

5. **Check** that every project sits at its pin with no tracked change (exit 0):

   ```sh
   orb -m cruxbuild python3 $M/crux-pe13-distributed/local/check_local_source.py \
     --tree $H/crux-pe13-offline-2026-09-25/pe13
   ```

### 3. Build PE

Build numbers have ten digits, `YYYYMMDDNN`; B uses `NN` 01–49. `FIRST` is the
build that created the managed cache. The first build starts a cold cache (about
2 h 40 min); later builds add `--resume` before the build number and reuse
`$H/crux-pe13-b-$FIRST`:

```sh
BUILD=<YYYYMMDDNN> FIRST=$BUILD
orb -m cruxbuild bash $M/crux-pe13-distributed/local/build-pe13-local.sh $BUILD \
  $H/crux-pe13-b-$FIRST $M/out/crux-b-$BUILD crux-pe13-local-$BUILD > out/crux-b-$BUILD.log 2>&1
cp out/crux-b-$BUILD.log out/crux-b-$BUILD/build.log
```

The log ends with `#### build completed successfully (…) ####`. A tree made by
`checkout-from-lock.py` has no `.repo`, so `Unable to export resolved manifest`
near the start is expected. Do not run another Android build (including the TWRP
build below) at the same time. The build applies the B-only Rosetta settings
(dexpreopt off, nsjail hidden) in a private overlay, so a B build's first boot is
slower than A's.

### 4. Make your install key

```sh
KEY=~/.crux-keys/crux-install.pem PUB=out/keys/crux-install.pub.pem RAW=out/keys/crux-install.p256.pub
openssl=$(brew --prefix openssl@3)/bin/openssl
mkdir -p ~/.crux-keys out/keys && chmod 700 ~/.crux-keys
(umask 077 && $openssl ecparam -name prime256v1 -genkey -noout -out $KEY)
$openssl ec -in $KEY -pubout -out $PUB
$openssl ec -in $KEY -pubout -outform DER | tail -c 64 > $RAW
wc -c < $RAW    # 64
```

Keep the private key out of every repository and log. `$RAW` (raw P-256 X‖Y)
goes into the install TWRP, `$PUB` verifies the ZIP signature. Set `KEY`, `PUB`
and `RAW` again in a new terminal. A lost key means a new key and a new install
TWRP; older ZIPs still install only with the install TWRP of their key.

### 5. Build U-Boot

```sh
orb -m cruxbuild bash -c "cd $M/crux-uboot && tools/crux/build-images.sh $H/uboot-out"
mkdir -p out/uboot && orb -m cruxbuild bash -c "cp -r $H/uboot-out/{boot,recovery,SHA256SUMS} $M/out/uboot/"
gh release download crux-uboot-$(git -C crux-uboot rev-parse --short=7 HEAD) -R coachpo/crux-uboot -p SHA256SUMS -O out/uboot/release-SHA256SUMS
grep -E ' (boot/boot|recovery/recovery)\.img$' out/uboot/release-SHA256SUMS | (cd out/uboot && shasum -a 256 -c)
```

The script needs a clean, full checkout with the `v2026.10-rc5` tag and takes
about 10 minutes. Both images print `OK`: they are byte-identical to the
`crux-uboot-<commit>` prerelease ([tools/crux/README.md](https://github.com/coachpo/crux-uboot/blob/master/tools/crux/README.md)).

### 6. Build the TWRP FIT and derive the install TWRP

Build the TWRP FIT in the VM. `setup-twrp.sh` syncs the 251 locked projects into
`/mnt/twrp` on the VM's own filesystem; sync and build take one to two hours:

```sh
orb -m cruxbuild bash -lc "set -e; export PATH=\$HOME/bin:\$PATH
  sudo install -d -o \$(id -u) -g \$(id -g) /mnt/twrp
  cd $M/twrp-crux
  scripts/setup-twrp.sh /mnt/twrp
  python3 scripts/check-source-lock.py /mnt/twrp
  scripts/build-twrp.sh /mnt/twrp
  scripts/package-release.py --tree /mnt/twrp --out $M/out/twrp-dist"
shasum -a 256 out/twrp-dist/twrp-crux-3.7.1_12.itb
```

Its SHA-256 must equal `SOURCE_FIT_SHA256` in
[`local/build-b-twrp.py`](../local/build-b-twrp.py); the derivation refuses any
other FIT. Then derive the install TWRP with your public key on the Mac:

```sh
mkdir -p out/install-twrp-build
aarch64-unknown-linux-gnu-gcc -Os -static -s -o out/install-twrp-build/preinit.elf \
  crux-pe13-distributed/local/ram_twrp_preinit.c
python3 crux-pe13-distributed/local/build-b-twrp.py --preinit out/install-twrp-build/preinit.elf \
  --source-fit out/twrp-dist/twrp-crux-3.7.1_12.itb --public-key $RAW \
  --mkimage crux-uboot/.output-mac-tools/tools/mkimage --out out/install-twrp
PROFILE=$(python3 -c 'import json; print(json.load(open("out/install-twrp/candidate.json"))["profile_id"])')
```

`out/install-twrp/` holds `twrp-b-install.itb` and `candidate.json`, whose
`install_key_sha256` is the SHA-256 of `$RAW` and whose `profile_id` is
`$PROFILE`.

### 7. Package and sign

```sh
INSTALL_TWRP_PROFILES=$PROFILE crux-pe13-distributed/local/prepare-pe13-local-payload.sh \
  $BUILD $H/crux-pe13-b-$FIRST out/crux-b-$BUILD
python3 crux-pe13-distributed/scripts/crux_zip.py sign --payload out/crux-b-$BUILD/zip-payload --key $KEY
python3 crux-pe13-distributed/scripts/crux_zip.py finalize --payload out/crux-b-$BUILD/zip-payload \
  --public-key $PUB --out out/crux-b-$BUILD/signed
(cd out/crux-b-$BUILD/signed && shasum -a 256 -c crux-pe13-$BUILD.zip.sha256)
```

The first command collects the images, builds the two identity-free FITs,
validates the images (`image-validation.json`) and writes the unsigned payload;
`INSTALL_TWRP_PROFILES` makes the ZIP accept your install TWRP. The last line
prints `OK`. Before you hand the ZIP to anyone, check that no host path or user
name reached it; every count must be 0:

```sh
Z=out/crux-b-$BUILD/signed/crux-pe13-$BUILD.zip P="$HOME|/home/$(orb -m cruxbuild whoami)|$(id -un)"
LC_ALL=C grep -a -c -E "$P" $Z
for m in $(unzip -Z1 $Z); do unzip -p $Z "$m" | LC_ALL=C grep -a -c -E "$P" | sed "s|^|$m: |"; done
```

`config/install-twrp.json` and `keys/` are the pins of path A (the maintainer's
key and install TWRP); the local path leaves them alone.

## Installing

Your files: `out/uboot/boot/boot.img`, `out/uboot/recovery/recovery.img`,
`out/install-twrp/twrp-b-install.itb` and
`out/crux-b-$BUILD/signed/crux-pe13-$BUILD.zip`, plus `vbmeta.img` from the
official MIUI fastboot package. You also need a serial terminal for the U-Boot
console: each U-Boot exposes a USB CDC-ACM console (USB ID `18d1:4ee0`;
`/dev/ttyACM*` on Linux, `/dev/cu.usbmodem*` on macOS), and
[`local/uconsole_watch.py`](../local/uconsole_watch.py) keeps one open across
reboots. The U-Boot menu moves with Volume Down and selects with Power; Volume Up
does nothing in U-Boot.

### First install

For a crux with an unlocked bootloader whose LUN0 holds the official MIUI table
(the table tools refuse any other). These steps were run end to end on
2026-11-25 with the maintainer's key and install TWRP, from the official MIUI
table to a running PE; the key combination in step 3 is untested.

1. **Prepare the four partition images:**

   ```sh
   head -c 33554432 /dev/zero > dtbo-zero.img     # dtbo must be all zero, or ABL skips U-Boot
   cp <MIUI package>/images/vbmeta.img vbmeta-disabled.img
   printf '\x00\x00\x00\x03' | dd of=vbmeta-disabled.img bs=1 seek=120 conv=notrunc   # flags 3: no verity/verification
   shasum -a 256 out/uboot/boot/boot.img out/uboot/recovery/recovery.img \
     out/install-twrp/twrp-b-install.itb out/crux-b-$BUILD/signed/crux-pe13-$BUILD.zip
   ```

   Compare the hashes with `out/uboot/SHA256SUMS`, `fit.sha256` in
   `out/install-twrp/candidate.json` and the ZIP's `.sha256`.

2. **Flash them from ABL fastboot.** Power on with Volume Down and Power held
   until FASTBOOT shows, then:

   ```sh
   fastboot getvar product      # crux
   fastboot flash dtbo dtbo-zero.img
   fastboot flash vbmeta vbmeta-disabled.img
   fastboot flash boot out/uboot/boot/boot.img
   fastboot flash recovery out/uboot/recovery/recovery.img
   fastboot reboot
   ```

   Do not let MIUI start after this: it may overwrite the Recovery partition.
   `fastboot reboot` starts the Boot U-Boot, which waits in its menu (there is
   no PE yet).

3. **Start the install TWRP in RAM from the Boot U-Boot.** On the U-Boot
   console, pick *Drop to shell* and enter `run usb_fastboot`. On the computer:

   ```sh
   fastboot stage out/install-twrp/twrp-b-install.itb
   fastboot continue
   ```

   The console comes back to the U-Boot prompt; enter one line:

   ```
   setenv fdt_high; setenv initrd_high; setenv bootargs; bootm start 0xC0000000; bootm loados; bootm ramdisk; if crux_install bootargs; then bootm prep; run boot_go; fi
   ```

   `boot_go` arms a 30 s hardware watchdog before handing over, so a kernel that
   hangs resets the phone. ABL's `fastboot reboot recovery` does **not** reach
   Recovery on crux. Holding Volume Up and Power at power-on is the usual way
   into Recovery, but it is untested here.

4. **Back up and read the table** in that TWRP. On the official table it runs
   read-only: `adb shell ls /crux-ram-twrp-guard.readonly` exists and
   `/crux-ram-twrp-guard.ready` does not.

   ```sh
   for n in persist persistbak modemst1 modemst2 fsg fsc; do
     adb exec-out "dd if=$(adb shell readlink -f /dev/block/by-name/$n | tr -d '\r') bs=1M 2>/dev/null" > $n.img
   done
   adb exec-out "dd if=/dev/block/sda bs=4096 count=8 2>/dev/null" > sda-head-8x4k.bin
   last=$(python3 -c "import struct;print(struct.unpack_from('<Q',open('sda-head-8x4k.bin','rb').read(),4096+48)[0])")
   adb exec-out "dd if=/dev/block/sda bs=4096 skip=$last count=6 2>/dev/null" > sda-tail-6x4k.bin
   ```

   Keep `2>/dev/null` inside the quoted device command, or dd's statistics end
   up in the image. Compare each image's SHA-256 with `adb shell sha256sum` of
   the same node before trusting it. Keep these backups somewhere safe; they
   belong to this phone only.

5. **Derive the PE table and go to the container:**

   ```sh
   python3 crux-pe13-distributed/local/lun0-gpt.py --head sda-head-8x4k.bin --tail sda-tail-6x4k.bin --out gpt
   adb reboot recovery
   ```

   `lun0-gpt.py` must report `source: official`. `adb reboot recovery` from TWRP
   makes ABL start the Recovery container, which prints
   `LUN0 layout differs; nothing to land` and waits in its menu.

6. **Write the table from the container's fastboot.** Pick *Enable fastboot
   mode*, run the command once without `--run` to see the plan, then:

   ```sh
   python3 crux-pe13-distributed/local/write-lun0-gpt.py --head sda-head-8x4k.bin --tail sda-tail-6x4k.bin \
     --gpt gpt --work gpt-write --run
   ```

   It first checks that the phone still holds exactly the captured table. It then
   writes only the changed blocks (the primary header and entries, and the
   backup entries and header), reads every written run back, and stops at the
   first failure.

7. **Install PE in the same fastboot session:**

   ```sh
   fastboot boot out/install-twrp/twrp-b-install.itb
   adb shell ls /crux-ram-twrp-guard.ready          # the guard now recognises the table
   adb push out/crux-b-$BUILD/signed/crux-pe13-$BUILD.zip /tmp/
   ```

   In TWRP: *Install*, go up to `/tmp`, pick the ZIP, swipe, and confirm with
   Volume Up when the installer lists its write targets. It then reboots into the
   container, which lands the FITs and starts PE. The first boot takes a few
   minutes.

### Updating, checking and rolling back

From a running PE:

```sh
adb reboot recovery                 # container menu: Enable fastboot mode
fastboot boot out/install-twrp/twrp-b-install.itb    # the install TWRP that ZIP accepts
adb push out/crux-b-$BUILD/signed/crux-pe13-$BUILD.zip /tmp/
```

Then install it in TWRP as above. A ZIP names the install TWRP profiles it
accepts (`twrp_profiles` in its `crux-install.txt`, also listed in its
`README.txt`), and the installer refuses any other. After the first boot,
`local/verify-pe-rom.py --identity out/crux-b-$BUILD/image-validation.json
--marker crux-pe13-local-$BUILD --out <new dir>` checks the build over root ADB,
read-only, for 300 s.

Rolling back is the same clean install with an older ZIP. Keep the ZIP, its
`.sha256` and the install TWRP of every build you know works.

To update a U-Boot, `adb reboot bootloader` into ABL fastboot, check
`fastboot getvar product` (`crux`), `fastboot getvar partition-size:boot`
(`0x8000000`) and the image SHA-256, flash one partition only
(`fastboot flash boot out/uboot/boot/boot.img` or `fastboot flash recovery
out/uboot/recovery/recovery.img`) and `fastboot reboot`; never update both at
once. If the Boot U-Boot no longer starts, ABL is expected to stay in its own
fastboot (untested); enter it with Volume Down and Power and flash a known-good
`boot.img` or `recovery.img` again, yours or one from a `crux-uboot` prerelease.

## Path A in a fork

Path A runs unattended on free standard `ubuntu-22.04` runners of a public
repository; a cold chain takes about 5–6.5 hours. Its prereleases
`crux-pe13-<build>-v<n>` carry the ZIP, its `.sha256`, `README.txt` and the
install TWRP it accepts (the tool Release named by `release_tag` in
`config/install-twrp.json`). To run it in a fork:

- Put the two snapshot sources in **private** repositories of yours, each as a
  Release asset made with `git archive` of the locked commit (the fetcher refuses
  a public snapshot repository). In the lock, point each project's `url` at
  `https://github.com/<owner>/<repository>` and its `release_snapshot` at that
  repository, Release and asset (IDs, tag, name, size, SHA-256); the commit and
  tree stay as they are. An archive you make yourself has a different SHA-256
  from the private snapshot's; that is expected. Set the secret
  `CRUX_SOURCE_SNAPSHOTS_TOKEN` to a token that can read those repositories.
- Make your install key as in [Make your install key](#4-make-your-install-key).
  Its public half goes into `keys/` as PEM and as raw 64-byte X‖Y, and
  `PUBLIC_KEY` in `scripts/release_sign.py` and `scripts/release_zip.py` points
  at the PEM. Store the private key as the secret `CRUX_INSTALL_SIGNING_KEY` of
  an environment named `install-signing`, limited to `main`.
- Derive the install TWRP with your public key (step 6), publish it as a tool
  Release in your fork and point `config/install-twrp.json` at it (`bytes`,
  `sha256`, `profile_id`, `release_tag`, `asset_id`). ZIPs signed with your key
  install only with that install TWRP.
- Enable Actions in the fork. The workflows and scripts take the repository
  from the running workflow (`GITHUB_REPOSITORY`), so the chain, its native
  reuse cache and its Releases stay inside the fork. Signing, publishing and the
  snapshot layers still run only on `main`.

## What has been tested

Device acceptance runs on one development phone with the maintainer's key and
install TWRP. A pass covers only what it lists, for the build it names:

- Signed ZIP clean install, FIT landing with readback CRCs, PE partition routing,
  FBE v2 and vold, and 300 s on one boot ID (`local/verify-pe-rom.py`).
- Boot with the ABL identity from both U-Boots. Credential-encrypted storage
  across a cold reset and an ordinary reboot. ART, keystore2 and Keymaster 4.0
  at runtime. SELinux denials compared against a reference build.
- Fingerprint enrolment and unlock, and the ambient light sensor, confirmed by
  hand. Since the display fix only 60 Hz remains.
- The first install above, including the install TWRP's read-only mode on the
  official table.

The local build steps above were run on a new VM on 2026-12-01 up to a signed
ZIP; a ZIP signed with a newly made key and its derived install TWRP have not
been installed on a phone.

**Not tested** on current builds: calls, SIM, mobile data, IMS and 5G
registration, Wi-Fi, camera, audio, vibration, charging and real power use,
suspend with the offline RTC, and most of the UI. TWRP's own UI beyond flashing,
MTP, decryption and backup/restore are not tested either.

## Pins in one place

| What | File |
| --- | --- |
| Every source project, its revision and the snapshot identities | `config/cloud-source-manifest.json` |
| The install TWRP every path A ZIP accepts and carries | `config/install-twrp.json` |
| The public key that verifies every path A signature | `keys/` |
| Install TWRP derivation input (twrp-crux FIT) | `SOURCE_FIT_SHA256` in `local/build-b-twrp.py` |
| U-Boot upstream tag and cross toolchain | `crux-uboot/tools/crux/build-images.sh` |
| TWRP sources | `manifests/crux-twrp.xml` in the TWRP repository |
