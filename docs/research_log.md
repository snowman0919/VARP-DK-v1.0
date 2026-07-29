# Research log

## G00 hypothesis

The preserved 16×4 INT8 MatVec baseline should produce
`[-271, 239, 287, 797]` in exactly 65 internal compute cycles, both in the
preserved physical-board result and in a fresh SpinalHDL/Verilator regression.

The result is used only as a correctness and cycle-observability anchor. It
does not predict projection-scale latency or establish the value of extra DDR3
channels, a memory FPGA, or any link architecture.
