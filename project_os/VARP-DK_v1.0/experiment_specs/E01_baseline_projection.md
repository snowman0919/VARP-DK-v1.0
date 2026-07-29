# E01 Baseline Projection

목적: 단일 채널 FIFO/linear/no-prefetch 기준 확보.

Workloads:
- attention 1024×1152
- lm_head 1152×4096
- MLP 1152×6912

반복:
- 고정 seed 3개 이상
- warmup 1
- repetition 5 이상

산출:
latency, bandwidth, starvation, utilization, row-hit.
