# Research Rules

## 과학적 규칙

1. 가설을 실험 전에 기록한다.
2. 비교 기준과 독립변수를 고정한다.
3. 실패·미달·역효과 결과를 보존한다.
4. 같은 데이터를 사후적으로 유리하게 재분류하지 않는다.
5. seed, 설정, commit, 도구 버전을 기록한다.
6. 평균만 보고하지 않고 p50·p95 또는 범위를 함께 기록한다.
7. 이론 peak와 시뮬레이션 유효값을 구분한다.
8. warmup·측정·반복 조건을 기록한다.
9. 파라미터 sweep 중 실패 구성도 결과에 포함한다.
10. baseline을 변경하면 전체 회귀시험을 다시 수행한다.

## 용어

- RTL measured: RTL counter에서 직접 나온 값
- DRAM simulated: DRAMsim3 timing 결과
- modeled: 수식 또는 결합 모델
- estimated resource: 합성 또는 단순 모델
- proposed: 구현되지 않은 구조
- physical measured: 실제 보드/계측기 값만 사용 가능

## 금지

- 시뮬레이션을 물리 검증으로 표현
- 이론 peak를 유효 대역폭으로 표현
- 별도 FPGA가 항상 유리하다고 가정
- 4채널이 최적이라고 사전 확정
- DDR3가 LPDDR/HBM보다 우수하다고 일반화
- 논문 목표에 맞지 않는 결과 삭제
