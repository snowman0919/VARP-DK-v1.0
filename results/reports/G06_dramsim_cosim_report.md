# G06 Verilator–DRAMsim3 Closed-Loop Co-simulation

Producer commit `d050523409e29fb9497ef34bcc2feea402f77df1` was exported with `git archive`. Contract `2.0.0` / `7c9fcf3f32c210d8610d290f5121b7686378a8fe00ce66638f5081c46ebcdd05` was used throughout.

The generated RTL and pinned DRAMsim3 model completed the recorded 1/2/4-channel matrix with traffic on every configured channel:

| Channels | Requests | Native transactions | DRAM cycles | Row-hit ratio | Mean busy ratio |
|---:|---:|---:|---:|---:|---:|
| 1 | 16 | 28 | 2087 | 0.962963 | 0.051749 |
| 2 | 16 | 28 | 2087 | 0.925926 | 0.025874 |
| 4 | 64 | 112 | 6655 | 0.927928 | 0.016679 |

The clean source passed the G06 Scala/Verilator suite, G04 memory and G05 link RTL regressions, schema validation, and 93 Python tests. The adapter's 139 checks passed in every native build. A separate 2-channel gate completed two ordered fences without creating a DRAM transaction for either fence. Independent one-channel gates preserved timeout and deadlock terminal summaries, raw rows, and final DRAM JSON. The 2-channel case repeated byte-for-byte for its summary, raw ledger, final JSON, and command traces.

The raw ledgers conserve accepted parent requests, mapped commands, successful 64-byte submissions, FIFO-matched callbacks, memory completions, and terminal consumption. Row metrics count issued DRAM commands. Channel busy ratios replay only clipped READ/WRITE data intervals from immutable command traces; they are not inferred from average bandwidth.

This is bounded callback-level simulation evidence. It does not claim FPGA timing closure, PHY or board bandwidth, signal integrity, power, thermal behavior, payload-data correctness, physical write completion, or end-to-end product performance.
