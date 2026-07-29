# Success Criteria

## MVP 성공

- 기존 16×4 MatVec 65-cycle baseline 재현
- Memory FPGA RTL의 queue, mapper, reorder가 동작
- Verilator–DRAMsim3 연결 성공
- 1/2/4 채널 실험 성공
- 세 대표 projection workload 실행
- bit-exact 또는 request-level correctness 검증
- CSV와 핵심 그림 자동 생성
- GUI에서 최소 설정 변경 및 실행 가능
- `make reproduce` 성공

## 이상향 성공

- 정책 플러그인 SDK
- 구조 A~E 비교
- random/stress/long run
- deadlock detector
- resume 가능한 sweep
- paper/presentation asset generator
- resource synthesis 선택 지원
- waveform package
- 자동 설계 검증 보고서
- release ZIP
- 문서만 보고 사용자가 새 정책 추가 가능

## Evidence Gate

Goal 완료에는 다음이 필요하다.

- 구현 commit
- 통과 테스트
- 재현 명령
- 설정 manifest
- raw result
- processed table
- 최소 한 개 시각화
- 해석
- 한계
- 다음 Goal handoff
