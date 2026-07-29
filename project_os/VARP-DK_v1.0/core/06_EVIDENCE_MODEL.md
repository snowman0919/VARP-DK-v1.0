# Evidence Model

## 실행당 필수 산출물

```text
results/runs/<run_id>/
├─ manifest.json
├─ config.resolved.yaml
├─ environment.json
├─ git_state.json
├─ stdout.log
├─ stderr.log
├─ raw_events.csv
├─ counters.json
├─ metrics.csv
├─ correctness.json
├─ waveform.fst          # 선택
├─ report.md
└─ checksums.sha256
```

## 집계 산출물

```text
results/tables/
results/figures/png/
results/figures/svg/
results/figures/pdf/
results/reports/
results/presentation/
```

## 필수 지표

- total cycles
- projection latency
- requests issued/completed
- effective bandwidth
- memory wait cycles
- link wait cycles
- queue wait cycles
- NPU starvation cycles
- row hit/miss
- channel utilization
- queue/FIFO peak occupancy
- reorder latency
- correctness
- timeout/deadlock
- seed

## 자동 보고서

- Architecture Summary
- Correctness Report
- Performance Report
- Bottleneck Attribution
- Sensitivity Report
- Evidence Provenance
- Claim Boundary
