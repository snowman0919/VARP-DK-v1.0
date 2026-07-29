# G00 16×4 INT8 MatVec baseline

## Result

- CPU reference: `[-271, 239, 287, 797]`
- Preserved DE10-Lite evidence: 20/20 exact,
  65 internal compute cycles (`physical measured`)
- Fresh SpinalHDL/Verilator rerun: exact outputs, 65 cycles
  (`RTL simulated`)
- Legacy HDL manifest unchanged:
  `995c738943ab6eb852cac96ff8d66adb9a4da5da2555fd57bff2dcdec795450c`
- Legacy data manifest unchanged:
  `c4fb90b69bad783110b63523ff063298279c07a7c8332ba3f80e3867129572dc`

## Known differences and limits

The board CSV is preserved evidence from Windows Pocket4/DE10-Lite; this Linux
run did not access the board. The fresh waveform comes from Verilator. JTAG
wall time is not compute latency. Neither result demonstrates projection-scale
latency, actual DDR3 bandwidth, end-to-end ONNX speedup, power, or product
performance. The legacy repository has no root license, so G00 records an
interface/import plan and uses only a temporary execution copy; no legacy HDL
is imported into the new implementation source tree.

## Reproduce

```bash
export PROJECT_ROOT=/home/monad/develop/workbench/varp-research-workbench
export LEGACY_HDL_ROOT=/home/monad/develop/ai_accel/sllm-fpga-decode-accelerator/hw/spinal
export LEGACY_DATA_ROOT=/home/monad/develop/ai_accel/sllm-fpga-decode-accelerator/logs/jtag_cycle_counter_clean_rebuild_final
make reproduce
```
