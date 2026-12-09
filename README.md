# Distributed Crux PixelExperience 13 development build

This repository produces the stock-ABL Crux PE13 `aosp_crux-userdebug`
standard non-A/B OTA. Both GitHub Actions (A) and the OrbStack build (B) use
Android's `otapackage` target. B never publishes here, and its Rosetta host
profile and build identity differ from A. See [the B guide](local/README.md).

To install the ROM on a crux (including the first install from official MIUI),
update or roll it back, or build it in a fork or on a Mac, start with the
[installation and build guide](docs/guide.md).

## Standard-runner build chain

`nightly.yml` checks the sources every night at 23:37 UTC. When the configured
Android 13 maintenance branch of a tracked fork or the commit recorded by a
snapshot repository moved, or `main` changed `scripts/`, `config/` or `.github/` since
the last full freeze, it takes the next CI build number of the Helsinki day
(`YYYYMMDD50` to `YYYYMMDD99`; local builds use `01` to `49`), pins the
sources, regenerates the device marker patch and its patched tree, commits as
`github-actions[bot]` and dispatches a full freeze. A night without changes, or
with a chain run still queued or running, starts nothing. Each stage then
dispatches the next one from its last job; partial runs (`source-only`,
`index`, `shard`) do not continue the chain. Build identities and upstream run
provenance are recorded with the
[published OTA releases](https://github.com/coachpo/crux-pe13-distributed/releases).
The entire path uses public-repository standard `ubuntu-22.04` runners.

Manual dispatch of `nightly.yml` forces a complete build even with no changes,
but does not start a duplicate while another chain is active. It allocates the
build number and marker just like the scheduled entry. `scripts/nightly.py`'s
`TRACKED` table names the explicit branches of the thirteen maintained ROM forks:
device, vendor blobs, kernel, recovery, frameworks, ART, the CAF audio, display
and WLAN HALs, the Wi-Fi HAL in hardware/interfaces, system/core, ADB and
vendor/aosp. Make is fixed at official `0189aa1e52e4461d6bfd9976f6d602e23738b34c`
and build-tools at official `7d311e630d48dcd46e6036e34e4d588bd9c064c9`, with
their expected trees. Other upstream projects stay pinned; the two private
snapshot inputs keep their separate identity checks. A repository
default-branch change never selects another Android version implicitly.

The official build-tools pin supplies nsjail to A's Soong host probe; graph
receipts record actual sandbox observations. A uses the official full
dexpreopt/profile defaults, and freeze verifies the generated configuration.
B's Rosetta nsjail and dexpreopt workaround lives only in its private source
overlay (`local/pe13-b-host-profile.py`). Android releasetools signs the OTA with the AOSP testkey.

Before cloud acceptance of code changes, run the
[isolated local cold preflight](local_replay/README.md): targeted graph/contract
checks, real cold high-risk tasks and the complete OTA packaging chain, expanding
the predecessor chain when needed. This maintenance check is not an unattended
nightly runtime dependency. A remains independent of the Mac and OrbStack;
LOCAL diagnostic outputs must never become A build or publication inputs.

| Stage | Maintained inputs and handoff |
| --- | --- |
| Prepare | `freeze-standard.yml` uses `config/cloud-source-manifest.json` and its pinned projects, patches and toolchains to create a fresh Soong/Kati graph. `prepare-standard.yml` indexes, slices and audits the cold input closure without compressing a capsule for every shard. The registry binds the current plan and each audited input descriptor. |
| Compile | `build-standard.yml` admits the current graph/index/registry and creates `cloud-build-context`. Actual dependency waves, admitted against `config/cloud-sharding-profile.json`, resolve each task only after its real predecessor outputs are known. A verified hit is adopted with original native provenance and a current-execution receipt; only a miss materializes a verified current capsule and runs native compilation. The summary validates every declared workflow slot, current receipt and original native output binding. |
| Assemble and verify | `assemble-standard.yml` admits same-run producer archives, verifies the OTA metadata, device assertion, writes, testkey signature, actual image bytes and privacy scan, then retains the unchanged OTA, checksum and receipt as an Actions artifact. |
| Release | `release.yml` binds the OTA to its successful compile and assembly. It can preflight without Release writes, stage a draft or publish a complete release `crux-pe13-<build>-v<n>`, marked as the latest release. |

A failed stage, dispatch or nightly check opens the issue `PE13 cloud build
<build> failed`, assigned to the owner, or comments on it if it is open. Re-run
the failed jobs on the same commit. Every consuming stage checks that its
upstream runs used its execution commit before consuming inputs.
If pipeline code changes, start a new full freeze (manual nightly is the unified
entry); do not continue new code against older prepared stage artifacts.
Verified source-layer reuse is governed by its byte contracts.

The execution digest covers `scripts/*.py`, `.github/workflows/*.yml`,
`.github/actions/**` and `config/*.json` except the source lock: changing any of
them makes every native task a miss on the next chain, a cold compile; duration depends on the admitted graph. Keep tools that A does not run out of those paths.

## Native-shard reuse

Native reuse is content-addressed, not accepted because Git SHAs or task names
match. Keys bind audited source bytes and resolved graph, execution policy,
host/runtime identity and exact predecessor output content. Adoption preserves
the original native producer; it does not relabel old bytes as newly compiled.
`force_cold=true` on manual nightly disables native adoption for the whole new
chain without clearing any cache or disabling verified source-layer reuse.
Kernel owners always miss because the kernel embeds date/user/hostname outside
the declared Ninja inputs.

The partition profile isolates build-identity outputs, the atomic kernel owner
and final image packaging from ordinary compilation. Exact recovery-resource,
installed-files and recovery-patch outputs keep those packaging helpers with
their image dependency chain. Ordinary Java, native and helper actions may share
a task to preserve real tool-bootstrap chains. Units are ordered by stable
primary output paths. The profile's wave capacity declares serial
reusable-workflow slots in the **same** compile execution; unused slots perform
no native work. Regenerate their declarations with
`python3 scripts/cloud_schedule.py --write-workflow` after an intentional policy
change. Missing, duplicate, empty, over-capacity or dependency-inverted actual
waves fail admission.

The Recovery tree and its image readers remain one packing unit. Target-files and
OTA stay on the same task because Android's OTA recipe reads the extracted
staging tree. The kernel remains a separate atomic unit.

Only a typed compile/assembly/preflight content-validation failure after actual
reuse qualifies for one same-pin cold retry. Transport, publication and
cancellation do not. Forced-cold executions cannot loop into another automatic
retry. See the [operation guide](docs/standard-runner-freeze.md) for stage
recovery, input reuse, expiry rules and release checks.

## OTA and installation

A release carries `aosp_crux-ota-<build>.zip` and its `.sha256`. The
standalone TWRP `recovery.img` is published separately in the
[TWRP project's Releases](https://github.com/coachpo/android_device_xiaomi_crux_twrp/releases). Each release is validated on the host by the
chain; releases are not tested on a device one by one. The OTA updates system,
vendor, boot, dtbo and vbmeta; it does not write recovery, firmware or user
data. For every install, including a later release, restore the official
partition layout as needed and Format Data in TWRP first; installing over
existing data is not tested. The public AOSP testkey checks integrity, not
authorship. See the [installation guide](docs/guide.md#installing).

## Checks

Source/graph/preparation and assembly artifacts are retained
for 3 days, source failure evidence 7 days, native shards/receipts and compile
context/summary 30 days, maintenance fixtures 1 day; the repository default is
90 days. These windows bound retries and re-publication; see the
[retention details](docs/standard-runner-freeze.md#acceptance-evidence-and-artifact-retention).

```sh
python3 -m unittest discover -s tests
actionlint
```

`test-artifact-retention.yml` tests the production `retain-artifact` helper's
retry/failure contract; it produces no compilation inputs. Production stages
collect their own runner resource samples.
