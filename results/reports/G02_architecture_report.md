# G02 architecture and schema lock

Producer commit `249ccf9c6439ebf5d1f353fb334bfcb3ff3f0d4f` was exported with `git archive`. The clean source
passed generated-file freshness, 22 Python tests, compiled C++ validation,
compiled Scala validation, and byte-for-byte parity across all three bindings.

Contract version: `1.0.0`  
Contract SHA-256: `4eec549a891283781fee458a4a4b5c3eb0796cbb7fd8634be46a4b3df18703c1`  
Canonical schemas: 8  
Request/response encoding: 256 bits each, little-endian  
Metric registry entries: 40

The architecture diagram is retained as `architecture.svg`. This is a build
and contract-validation result, not a hardware performance result. G02 does not
claim policy/RTL correctness, DRAM timing or bandwidth, or physical behavior.
