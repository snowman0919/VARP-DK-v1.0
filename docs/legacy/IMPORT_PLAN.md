# G00 legacy import plan

## Identified baseline

- RTL: `src/main/scala/qk/DecodeMatVecInt8.scala` below
  `$LEGACY_HDL_ROOT`
- Test: `src/test/scala/qk/DecodeMatVecInt8Sim.scala`
- Board data: `fpga_jtag_matvec.csv` below `$LEGACY_DATA_ROOT`
- Board summary: `fpga_jtag_summary.json`
- Expected 16×4 output: `-271 239 287 797`
- Expected internal cycles: `65`

## Import decision

No legacy HDL is imported into the implementation tree during G00. The legacy
repository has no root license file, so its code is used only as a read-only
baseline and copied to a transient build directory for reproduction. G02 will
define interfaces from the documented behavior; any later source reuse
requires explicit license/ownership evidence.

## Minimal functional contract

- signed INT8 activation vector of length 16
- four signed INT8 weight rows of length 16
- signed 32-bit accumulation
- one multiply-accumulate per active cycle for the legacy `tileDim=1` case
- deterministic output pulse after 65 counted cycles

This contract is a behavioral observation, not a claim that the new memory
workbench must retain the legacy microarchitecture.
