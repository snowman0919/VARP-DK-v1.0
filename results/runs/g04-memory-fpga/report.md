# G04 Memory FPGA RTL

Producer commit `0fe2d75a710e142f34e07394175cfbe7a77727ea` was exported with `git archive`. The clean source
passed 6 G04 SpinalHDL/Verilator tests, schema and G03 plugin
regressions, and 55 Python regression tests.

- Contract: `1.1.0` / `33c92c1c1abd0a2974dc4599ab59a3de28d993947256222d46f9d28b58f63a0c`
- Random requests: 32
- Integrated channel counts: 1, 2, 4
- Deterministic waveform seed: 1025 (`0x401`)
- Waveform SHA-256: `f3089f1cd2c9f6acfff29eac4b53b293d26a73b9d50144af409913ca60710a7d`

The functional suite covers no-loss, duplicate suppression, acceptance-order
response release, backpressure, queue full, reset-epoch isolation, deterministic
response aggregation, reserved-ID prefetch stall/reinjection, and ID exhaustion
without wrap.

This is bounded RTL-simulation evidence. It does not claim DRAM timing or
bandwidth, chip-link behavior, synthesis/timing closure, physical hardware
performance, power, thermal behavior, or end-to-end LLM acceleration.
