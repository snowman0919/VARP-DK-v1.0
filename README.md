# Virtual Accelerator Research Workbench

This is the independent implementation repository governed by
`project_os/VARP-DK_v1.0`. The current completed scope starts at G00: a
read-only intake of the legacy 16×4 INT8 MatVec and an independently rerun
SpinalHDL/Verilator baseline.

## Environment

```bash
export PROJECT_ROOT=/home/monad/develop/workbench/varp-research-workbench
export LEGACY_HDL_ROOT=/home/monad/develop/ai_accel/sllm-fpga-decode-accelerator/hw/spinal
export LEGACY_DATA_ROOT=/home/monad/develop/ai_accel/sllm-fpga-decode-accelerator/logs/jtag_cycle_counter_clean_rebuild_final
```

The legacy roots are inputs only. G00 hashes every file before and after the
rerun, executes a temporary copy outside those roots, and fails if either
manifest changes.

## G00 commands

```bash
make doctor
make smoke
make test
make g00
make validate
```

`physical measured` denotes the preserved DE10-Lite board CSV. The fresh local
rerun is labeled `RTL simulated`; it is not a new physical-board measurement
or an end-to-end LLM acceleration result.
