# G01 reproducible bootstrap report

## Result

All five clean-directory stages passed from Git commit `45f32ffe5c038efbafc91671cb8fdcfd9485fa58`:

1. project-local Python environment and pinned dependency checkout
2. strict tool/version doctor
3. GUI-readiness diagnostics (full GUI runtime remains deferred to G09)
4. Python + native CTest + SpinalHDL elaboration smoke
5. pinned DRAMsim3 shared-library build

DRAMsim3 is fixed at `29817593b3389f1337235d63cac515024ab8fd6e` and its MIT license was verified.

## Failure retained

The first development bootstrap attempt failed because `wheel` was absent from
the initial lock. `wheel==0.45.1` is now explicit, and the clean-room rerun
passed. This was a bootstrap-lock defect, not a simulator result.

## Limits

G01 proves the recorded x86-64 Linux build environment only. The
`BootstrapProbe` is an elaboration probe, not memory-subsystem RTL evidence.
Building DRAMsim3 does not validate DDR timing, channel scaling, bandwidth, or
physical hardware.

## Reproduce

```bash
make bootstrap
PYTHONPATH=src .venv/bin/python -m varp.doctor --strict
make test-all
```
