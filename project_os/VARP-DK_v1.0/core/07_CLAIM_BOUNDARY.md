# Claim Boundary

## 주장 가능

- SpinalHDL RTL의 기능 정합성
- Verilator 기준 주기 수
- DRAMsim3 기준 DDR3 timing
- 특정 모델·설정에서의 유효 대역폭
- 구조 A~E의 사전 실리콘 비교
- 채널 수·링크 폭·큐 정책의 상대적 효과
- 시뮬레이션 조건에서의 starvation
- 합성 도구 실행 시 자원·timing 결과

## 주장 불가

- 실제 PCB 성능
- 실제 DDR3 실효 대역폭
- 실제 FPGA 간 링크 지연
- 실제 모바일 전력·열
- 실제 ONNX Runtime end-to-end speedup
- 모든 LLM에 대한 일반화
- 실제 제품 가격 대비 성능

## 문장 예

좋음:

> DRAMsim3와 Verilator를 결합한 사전 실리콘 모델에서 4채널 구성이 2채널 대비 MLP workload의 starvation ratio를 줄였다.

나쁨:

> 4채널 DDR3 가속기가 모바일 LLM을 실제로 가속한다.
