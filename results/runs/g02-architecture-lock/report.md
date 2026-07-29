# G02 architecture and schema lock

Producer commit `63093869a97237150e544b7affcbdd840e728070` was exported with `git archive`. The clean source
passed generated-file freshness, 25 Python tests, compiled C++ validation,
compiled Scala validation, and byte-for-byte parity across all three bindings.

- Contract version: `1.0.0`
- Contract SHA-256: `5c7a5a1cd13cc6e5b7242a3417d2050509c300ba1a49c0d041dfac7ab057c944`
- Canonical schemas: 8
- Request/response encoding: 256 bits each, little-endian
- Metric registry entries: 40

The architecture diagram is retained as `architecture.svg`. This is a build
and contract-validation result, not a hardware performance result. G02 does not
claim policy/RTL correctness, DRAM timing or bandwidth, or physical behavior.
