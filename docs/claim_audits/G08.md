# G08 Claim Audit

| Claim | Evidence | Classification | Boundary |
|---|---|---|---|
| Nine CLI commands share one Python service | CLI matrix and API unit tests | software behavior | No GUI claim until G09 |
| Run artifacts are source/config/plugin bound | manifest, producer blob closure, checksums | provenance | No toolchain performance claim |
| Direct and replay results agree byte-for-byte | `correctness.json`, result and trace hashes | reference correctness | Not RTL or native co-simulation |
| Sweep failures remain visible and resumable | immutable snapshots and append-only attempts | experiment-management behavior | No statistical result claim |
| A retained run reproduces from producer archive bytes | clean-room reproduce matrix | reproducibility | Requires producer commit objects to remain available |

## Excluded claims

The G08 run report and evidence exporter must not describe timing,
bandwidth, latency, utilization, energy, thermal behavior, model quality,
FPGA implementation, or architectural superiority. Those require the
later experiment, stress, and evidence stages.

## Falsification

The claims above are rejected if any closed inventory admits an extra or
missing file, any checksum or producer blob differs, a plugin identity is
not exact, direct/replay result bytes differ, a failed sweep case disappears
on resume, an expected CLI failure lacks stage/log/rerun fields, or archive
reproduction changes any of the 12 run files.
