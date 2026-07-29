# G03 policy plugin SDK

Producer commit `19dda7965e029daddb0ccc8f1201f49ff3a46025` was exported with `git archive`. The clean source
passed contract validation, 45 Python regression tests, normalized
Python/Scala parity for 11 plugins, and canonical
fixture checks for mapping, queue, prefetch, and workload policies.

- Contract: `1.1.0` / `33c92c1c1abd0a2974dc4599ab59a3de28d993947256222d46f9d28b58f63a0c`
- Model golden cases: 12
- Canonical fixture cases: 30
- Model trace SHA-256: `d7d39ec2fdaee63355a2bba016eebff14b8278992bd2aa1e1daad0c028d67331`
- RTL fixture SHA-256: `0517b28748b558c486d5964770810937d6a08e426b8864e686373f9740aec142`

This is a plugin build/reference and bounded RTL-simulation result. It does not
claim G04 memory-pipeline behavior, DRAM performance, FPGA timing closure, or
physical hardware performance.
