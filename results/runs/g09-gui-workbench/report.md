# G09 GUI Research Workbench Evidence

## Outcome

The real PySide6 offscreen smoke passed all ten tabs, valid Structure A and
Structure D runs, active Stop cancellation, recorded metric presentation,
comparison, waveform dry-run, and atomic evidence export.

## Verification

- Producer commit: `1b87ad2d276bc02715833c7b52d81c442647d4fe`
- Core-only regression: 128 tests
- GUI regression: 128 tests
- Runs: `g09-structure-a`, `g09-structure-d`
- Active Stop: `RUN_CANCELED`
- Comparison baseline: `g09-structure-a`
- Tabs: Environment, Workload, Architecture, Policies, Run, Sweep, Results, Waveform, Evidence, Logs
- Metrics: request_count, trace_bytes, result_count, result_bytes
- Waveform dry-run: `{"arguments": ["results/runs/g04-memory-fpga/waveform.vcd"], "program": "gtkwave"}`
- Export manifest SHA-256: `da9d67e2618edd96cee307669a14b0447b42a1a36d3189c01b48c3fc327d6a32`
- Screenshot SHA-256: `d5a33d01b0a6c0e1d1a26cdfb1197ab6f569948f9671447b374e4107d46eee44`

## Claim boundary

The screenshot and GUI state establish presentation and control wiring only.
They do not establish RTL execution, DRAM timing, bandwidth, latency,
energy, physical-memory behavior, model quality, or an architecture winner.
