# G10 Experiment Matrix Operations Evidence

## Outcome

- Matrix and operations gate: **pass**
- Scientific execution gate: **partial**
- G10 overall: **incomplete**
- Levels / cells / children: 56 / 66 / 990
- Invalid configurations: 135
- Unsupported backends: 855
- Numeric scientific observations: 0
- Matrix manifest SHA-256: `fa179edfce05e4ad7b2993be5d09261ee3e86d0f81ad19048ff603dda4f00716`

All failed and unsupported configurations are preserved.  Existing G04-G06
artifacts are capability references only and were not promoted or multiplied.

## Unresolved families and missing observations

| Family | Invalid | Unsupported | Missing configuration/backend | Registered primary metrics | Deltas |
|---|---:|---:|---|---|---|
| S | 0 | 225 | qualifying unified G10 timing backend | projection latency; effective bandwidth; starvation ratio; channel busy ratio; row-hit ratio | not_observed |
| C | 0 | 45 | qualifying unified G10 timing backend | projection latency; effective bandwidth; starvation ratio; channel busy | not_observed |
| R | 30 | 30 | DDR-800/1066 registered profiles and a qualifying unified timing backend | projection latency; effective bandwidth; channel busy | not_observed |
| QD | 0 | 60 | qualifying unified G10 timing backend | queue wait p50/p95/max; mean/peak occupancy; effective bandwidth; projection latency | not_observed |
| QP | 0 | 45 | qualifying unified G10 timing backend | queue wait p50/p95/max; occupancy; effective bandwidth | not_observed |
| M | 45 | 30 | contract-named plugins where invalid and a qualifying unified timing backend | row-hit ratio; bank conflicts; per-channel transaction balance; requests completed | not_observed |
| P | 60 | 30 | contract-named plugins where invalid and a qualifying unified timing backend | starvation ratio; prefetch useful/wasted/deduplicated; queue occupancy | not_observed |
| L | 0 | 180 | qualifying unified G10 timing backend | effective bandwidth; link wait; wire busy; payload efficiency | not_observed |
| LL | 0 | 60 | qualifying unified G10 timing backend | link wait; projection latency | not_observed |
| LF | 0 | 45 | qualifying unified G10 timing backend | RX FIFO stall; projection latency | not_observed |
| CR | 0 | 45 | qualifying unified G10 timing backend | starvation cycles/ratio; delivered bandwidth | not_observed |
| LR | 0 | 60 | qualifying unified G10 timing backend | link wait; projection latency; delivered bandwidth | not_observed |

There are no lower/equal/higher descriptive deltas because no permitted
comparison has complete full observations.

## Claim boundary

This bundle establishes deterministic matrix expansion, capability
classification, failure preservation, append-only state/attempt records,
resume/recovery plumbing, aggregation, and independent replay validation.
It does not establish an A-E performance comparison, timing, bandwidth,
utilization, queue, mapping, prefetch, consumer, or physical result.
