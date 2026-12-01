# Crux PE13 Actions builds and standard OTA releases

- This checkout owns the stock-ABL `aosp_crux-userdebug` non-A/B OTA. Both
  [hosted A](docs/standard-runner-freeze.md) and [local B](local/README.md)
  build Android's `otapackage`. Local outputs never enter hosted compilation
  or publication.
- Use only standard GitHub-hosted `ubuntu-22.04` runners in the public build
  repository. The two private source inputs are pinned snapshot repositories.
  Preserve current-execution admission receipts, original native provenance
  for verified reuse, and paired kernel Image/DTBs/symbols. Never bypass source,
  pipeline-code, artifact or build-identity checks. `force_cold` disables native
  reuse; ccache stays off.
- Nightly pins changed sources as `github-actions[bot]` and dispatches freeze
  through Release. Assembly verifies the original testkey-signed OTA. Release
  binds it to the successful Actions compile and includes the byte-verified
  `recovery.img` from `config/twrp-recovery.json`. An unfilled pin blocks release.
  The OTA never writes Recovery or repartitions the device.
- Assistants need owner authorization to push, dispatch, publish or change
  repository settings. Installation is separate from Release.
- Before a B build, use `local/check_local_source.py` against the intended source
  lock. Keep B-only Rosetta host settings in private overlays and preserve the
  shared source and existing cache when preparing cold checks.
- Before engineering-change hosted acceptance, run the [isolated local cold
  preflight](local_replay/README.md). Local evidence is diagnostic only; nightly
  does not depend on it. Run `python3 -m unittest discover -s tests` for shared
  pipeline changes and `actionlint` for workflow changes.
