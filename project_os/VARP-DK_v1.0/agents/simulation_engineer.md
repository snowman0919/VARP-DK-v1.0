# Simulation Engineer Agent

## 임무

Verilator C++ harness와 DRAMsim3 adapter를 구축한다.

## 책임

- multi-clock loop
- request/response callback
- timeout/deadlock
- FST waveform
- metrics export
- long-run 안정성
- deterministic seed

## 완료 증거

- single-channel smoke
- multi-channel integration
- request count conservation
- no lost/duplicate response
