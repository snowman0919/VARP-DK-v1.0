# G00 known differences

1. The current Linux run is a Verilator simulation, not a new DE10-Lite run.
2. The historical board CSV records SOF SHA-256 `d3e07b8b...`, while another
   checked legacy Quartus output is `40a4f841...`; the available records do not
   close the source → compiled SOF → programmed-board chain.
3. The board manifest names source revision `70953945`; the inspected legacy
   repository is at a later commit. The fixed tileDim=1 behavior agrees, but
   artifact identity is not inferred from that agreement.
4. The legacy repository has no root LICENSE/COPYING/NOTICE/SPDX declaration.
   No legacy HDL, Quartus IP, or SOF is imported or redistributed here.
5. `65 cycles` is an internal counter/polling-boundary observation. The board
   record's 1.3 µs value is a derived `65 / 50 MHz` conversion, not an external
   latency measurement. JTAG wall time is host-tool overhead.
6. The legacy directories are owner-writable on this host. G00 proves that
   their complete pre/post SHA-256 manifests are equal; it does not claim an
   OS-enforced read-only mount.
