# G07 — Workload and Reference Engine

## 목표

대표 투영 workload, deterministic/random trace와 correctness reference를 생성한다.

## 대상

- attention 1024×1152
- lm_head 1152×4096
- MLP 1152×6912
- sequential/random stress

## Gate

같은 seed가 동일 trace와 결과를 생성해야 한다.
