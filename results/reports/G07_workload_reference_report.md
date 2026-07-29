# G07 Workload and Reference Report

Producer commit: `705d08997c40621d3c6fcce01cb7dac7cf1af46d`

Contract: `1.0.0` / `679c9bd82abe35d8d772a92f6e671d4616985473728033f4ab48651db8705ca3`

The complete sequential and SplitMix64/Fisher-Yates traces for all three
locked projections were regenerated twice in isolated processes. A
primitive-only direct INT8 projection and an independent bit-level RequestV1
replay produced identical signed-INT32 result bytes for both trace orders.

| Workload | K | N | requests | trace bytes/order | result bytes/order | result SHA-256 |
|---|---:|---:|---:|---:|---:|---|
| `attention` | 1024 | 1152 | 9216 | 368640 | 4608 | `99e462f0c303754352766c419feb5129d826f273070ad0ebb00a56db30de304b` |
| `lm_head` | 1152 | 4096 | 36864 | 1474560 | 16384 | `ffe39333c22662607d80b7ebafc34dcdc47c4440d88d9b2de1d3e6c5eba37eb4` |
| `mlp` | 1152 | 6912 | 62208 | 2488320 | 27648 | `04d327375c7aea6ba0c0880fdad318764bbc922b4abd1db9617c3108665eba49` |

Seed 7 is retained in full. Seed 19 was independently generated and its
twelve logical artifact digests are retained for validation. The full Python
regression passed 103 tests.

No timing, bandwidth, model-quality, RTL-compute, or physical-memory claim is
made by G07.
