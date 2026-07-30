# G10 Pre-registered Matrix Hypotheses

| Family | Alternative | Null | Control | Primary metrics | Permitted comparison |
|---|---|---|---|---|---|
| S | A–E may change latency, bandwidth, and starvation | matched distributions are equal | E01 linear structure presets at each workload | projection latency; effective bandwidth; starvation ratio; channel busy ratio; row-hit ratio | A→B; B→C; C→D; D→E only |
| C | more channels may reduce latency/starvation and raise bandwidth | channel count produces no change | direct-DDR A/1, B/2, and B/4 presets | projection latency; effective bandwidth; starvation ratio; channel busy | each channel preset against the other direct-DDR presets |
| R | registered DDR profile choice may change memory service | profile choice produces no change | complete registered profile tuples | projection latency; effective bandwidth; channel busy | each complete profile versus 1600; no rate-only attribution |
| QD | depth may reduce wait until saturation | queue depth produces no change | D control anchor with queue depth varied | queue wait p50/p95/max; mean/peak occupancy; effective bandwidth; projection latency | each depth versus 8 |
| QP | scheduling may change wait tail without changing correctness | queue policy produces no change | D control anchor with queue policy varied | queue wait p50/p95/max; occupancy; effective bandwidth | each policy versus fifo |
| M | mapping may change row locality and channel balance | mapping produces no change | D control anchor with mapping varied | row-hit ratio; bank conflicts; per-channel transaction balance; requests completed | each mapping versus burst_interleaved |
| P | prefetch may reduce starvation at traffic and pressure cost | prefetch produces no change | bundled D/none and E/non-none presets | starvation ratio; prefetch useful/wasted/deduplicated; queue occupancy | each policy versus none |
| L | link count and width may relieve link limits | link grid produces no change | bundled C/count1 and D/count2-or-4 presets | effective bandwidth; link wait; wire busy; payload efficiency | each grid cell versus 2×128 |
| LL | latency may increase link and projection delay | link latency produces no change | D control anchor with fixed latency varied | link wait; projection latency | each value versus 2 |
| LF | FIFO depth may reduce receiver stalls | FIFO depth produces no change | D control anchor with credit depth fixed at 2 | RX FIFO stall; projection latency | each value versus 4 |
| CR | demand rate may change starvation | consumer rate produces no change | D control anchor with consumer rate varied | starvation cycles/ratio; delivered bandwidth | each value versus 16/1 |
| LR | faster simulated link clock may reduce wait | link period produces no change | D control anchor with link period varied | link wait; projection latency; delivered bandwidth | each period versus 10,000,000 fs |

A failed or unsupported child cannot decide either hypothesis.
This matrix/operations delivery records capability gaps only and makes no timing, bandwidth, architecture-winner, materiality, significance, or physical-performance claim.
