# Local B standard OTA build

B builds `aosp_crux-userdebug` with `m otapackage` in the OrbStack Ubuntu 22.04
amd64 VM using Rosetta. It uses the official stock-ABL partition contract and
the AOSP testkey. No local output is an A build or publication input.

A managed cache lives on Btrfs in the VM. The script runs with a private
mount namespace and fresh read-only-lower source/kernel overlays, with neutral
logical paths under `/srv/crux` and `crux@build` as the build identity.
It applies the B-only Rosetta settings there (dexpreopt/profile off, nsjail
hidden). Do not run another Android build concurrently.

## Prepare and check the source

1. On a new VM, create the checkout the build reads. `checkout-from-lock.py` makes a
   shallow Git checkout of every project of `config/cloud-source-manifest.json` at its
   locked revision under `$H/crux-pe13-offline-2026-09-25/pe13`, the kernel project as
   `$H/crux-kernel-cepheus` linked into the tree, and the lock's layout links and copies.
   Pass each of the two private snapshot projects with `--snapshot` as either
   - the `git archive` tar.gz asset of the snapshot Release the lock names
     (`release_snapshot`). Its size, SHA-256 and recorded commit must equal the
     lock; it has no commit object, so the project gets one local commit whose tree
     must equal `expected_tree`; or
   - a Git bundle or repository holding the locked commit (for example from the
     Archive.org bundles): commit and tree must equal the lock.

   It can run again and keeps finished projects and any project with tracked changes.

   With the `CRUXBK` USB source mirror, fetch the PixelExperience and googlesource
   projects from it: extract the baseline package's `pe13/.repo/project-objects/`
   in the VM (commands in [`docs/guide.md`](../docs/guide.md#create-the-pe-source-tree-for-b))
   and let `usb-mirror-gitconfig.py` write one exact URL rewrite per locked project,
   to the mirror when it holds the pinned commit and otherwise to the project's own
   URL. Its stderr report names every project left on its remote and why:

   ```sh
   gh release download snapshot-<gms revision> -R <owner>/<gms snapshot repository> -D <dir>
   gh release download snapshot-<faceunlock revision> -R <owner>/<faceunlock snapshot repository> -D <dir>
   orb -m cruxbuild python3 $M/crux-pe13-distributed/local/usb-mirror-gitconfig.py \
     --forks /mnt/mac/Volumes/CRUXBK/pe13-pe-forks \
     --objects $H/usb-baseline/crux-pe13-offline-2026-09-25/pe13/.repo/project-objects \
     > out/usb-mirror.gitconfig
   orb -m cruxbuild env GIT_CONFIG_GLOBAL=$M/out/usb-mirror.gitconfig \
     python3 $M/crux-pe13-distributed/local/checkout-from-lock.py \
     --snapshot vendor/gms=<dir>/<gms asset>.tar.gz \
     --snapshot external/faceunlock=<dir>/<faceunlock asset>.tar.gz --jobs 8
   ```

   The revisions, repositories and asset names are the `release_snapshot` entries of
   `config/cloud-source-manifest.json`; `<dir>` must be visible to the VM, such as a
   path under `/mnt/mac`. Without the drive, drop `env GIT_CONFIG_GLOBAL=…`; every
   project then comes from its original remote.

2. Check the source tree in the VM. Every project must be at the pin of
   `config/cloud-source-manifest.json` (a snapshot project restored from its tar.gz
   asset: at the locked tree) with no tracked change:

   ```sh
   M=/mnt/mac$PWD H=$(orb -m cruxbuild printenv HOME)
   orb -m cruxbuild python3 $M/crux-pe13-distributed/local/check_local_source.py \
     --tree $H/crux-pe13-offline-2026-09-25/pe13
   ```


Run from the workspace root with `M=/mnt/mac$PWD` and
`H=$(orb -m cruxbuild printenv HOME)`. Keep the logical source, kernel and OUT
mount points in `/srv/crux` empty outside the build namespace.

## Build and collect the OTA

Choose a ten-digit build number (B suffix 01–49) and a new evidence directory:

```sh
orb -m cruxbuild bash "$M/crux-pe13-distributed/local/build-pe13-local.sh" \
  --resume BUILD "$H/crux-pe13-b-CACHE" "$M/out/crux-b-BUILD" crux-pe13-local-BUILD
```

Omit `--resume` for a new cold cache. Use `--seed-from STATE` to create a
separate cache with mandatory reflinks, preserving the original. The script
refreshes generated build identities when the build number changes and checks
the installed properties and target-files AVB arguments before writing the
success stamp. On trees created directly from the lock, `repo manifest` is not
available; the source-state report and exact inputs still identify the build.

Optional positional patches after the marker apply at `-p1` from the Android
root. Kernel-only patches apply at `-p4` to the kernel overlay. Make patches
against the actual locked bases; do not repeat a change already in a checkout.
The script records all applied patches. The OTA is under the cache's
`android-out/target/product/crux/aosp_crux-ota-BUILD.zip`. Copy the OTA rather
than repacking it and check SHA-256, metadata, updater script, AVB identity,
DTBO and built properties before handing it off. See the [installation
guide](../docs/guide.md#installing) for device prerequisites.

## Tests

```sh
python3 local/test-local-build-state.py
python3 local/test-b-host-profile.py
python3 local/test-checkout-from-lock.py
python3 local/test-usb-mirror-gitconfig.py
```
