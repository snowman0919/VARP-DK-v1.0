# G03 contract 1.1 decision

G02 locked version 1.0.0 and its evidence remains validated against its
producer commit. G03 makes one backward-compatible schema change: workload and
policy names are syntactically validated strings and their exact API/
implementation versions, capabilities, defaults, and parameters are resolved
by the plugin registry. This replaces closed name enums so a new manifest can
be selected without editing the canonical experiment schema.

RequestV1, ResponseV1, their 256-bit encodings, clocks, metrics, raw events,
structure constraints, and claim boundaries are unchanged. The minor version
is 1.1.0. Unknown registry identities remain configuration errors.

