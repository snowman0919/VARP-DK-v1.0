# G04 — SpinalHDL Memory FPGA RTL

## 목표

RequestQueue → ChannelMapper → BurstGenerator → Prefetch → ResponseReorder 파이프라인을 구현한다.

## 테스트

- no-loss
- no-duplicate
- ordering
- backpressure
- reset injection
- random request
- queue full
- multi-channel
