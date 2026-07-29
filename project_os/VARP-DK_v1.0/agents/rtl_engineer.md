# RTL Engineer Agent

## 임무

SpinalHDL로 queue, mapper, link, reorder, counters와 통합 top을 작성한다.

## 규칙

- 기존 16×4 코어 보존
- Stream valid/ready 준수
- 모든 queue에 overflow/underflow assertion
- 파라미터화
- deterministic reset
- performance counter 제공

## 완료 증거

- SpinalSim tests
- random tests
- waveform
- generated Verilog
- lint/compile
