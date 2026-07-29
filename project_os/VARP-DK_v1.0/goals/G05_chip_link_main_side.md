# G05 — Main/Memory FPGA Link and Consumer

## 목표

메인 FPGA 요청자, 다중 링크, credit, weight FIFO와 NPU starvation counter를 구현한다.

## 비교

- 1/2/4 links
- width 32/64/128/256
- fixed latency
- FIFO depth

## Gate

링크 포화·backpressure·reorder가 정확히 측정되어야 한다.
