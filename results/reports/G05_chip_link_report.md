# G05 Chip-Link and Main-Side Consumer

Producer commit `5add124e46ee1f4d47e04739b2d7567c2d2d7855` was exported with `git archive`. The clean source
passed 14 G05 SpinalHDL/Verilator tests, the G04 RTL regression,
schema and plugin checks, and 67 Python tests.

- Contract: `1.2.0` / `4725dcc302c7531d3e82f63be210195b9288eb223938740203dedc0525d6e11a`
- Numerical RTL sweep: 19 cases (12 link-count/width matrix cases,
  4 fixed-latency cases, and 3 FIFO/credit-depth cases)
- Sweep workload: 32 packets, 128 abstract payload bytes per packet
- Integration conservation: 3 accepted = 3 terminal,
  224 delivered = 224 consumed bytes
- Integration wire bytes: 144 request +
  368 response
- Integration receiver-FIFO stalls: 0
- Lowest observed sweep cycle count: 112
  (4 links, 256 bits)

The count/width matrix records the observed cycle count for every case without
assuming a monotonic trend. The sensitivity rows retain fixed baselines while
varying propagation latency or FIFO/credit depth. These are not DRAM or
end-to-end accelerator results, and they do not establish that the widest,
deepest, or most numerous physical link is preferable after cost, timing, CDC,
board, or memory constraints.

All cycle, busy, credit, reorder, FIFO, and starvation values are bounded
packet-level RTL-simulation evidence. Physical transceiver latency, signal
integrity, hardware CRC rate, board bandwidth, synthesis, power, thermal, and
DRAM timing claims are prohibited at this stage.
