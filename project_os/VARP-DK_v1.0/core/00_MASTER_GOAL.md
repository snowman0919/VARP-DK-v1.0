# Master Goal

## 목표

새로운 독립 Git 저장소에 **Virtual Accelerator Research Workbench**를 구축한다.

이 플랫폼은 온디바이스용 저비용·고효율 LLM 외부 가속기의 메모리 구조를 실제 보드 제작 전에 탐색하기 위한 연구 장비다. 연구자는 SpinalHDL RTL, DDR3 채널 수, 큐 깊이, 주소 배치, prefetch, 칩 간 링크와 연산 소비율을 변경하고, 재현 가능한 실험 증거를 자동 생성할 수 있어야 한다.

## 핵심 폐루프

```text
Projection workload
→ Main-FPGA request/consumption model
→ Chip-to-chip link
→ Memory-FPGA RTL
→ DRAMsim3 DDR3 timing
→ response/reorder
→ NPU consumption
→ metrics/evidence
```

## 연구 범위

### 구현

- 기존 SpinalHDL 16×4 INT8 MatVec 회귀시험
- NPU 소비 모델 또는 매개변수화된 다중 MatVec 배열
- 메인 FPGA–메모리 FPGA 링크
- 요청 큐
- 채널 매퍼
- burst generator
- optional prefetch
- 응답 재정렬
- 1/2/4 DDR3 채널
- Verilator–DRAMsim3 공동 시뮬레이션
- CLI와 연구 GUI
- sweep 및 evidence generator

### 제외

- 실제 PCB
- 실제 PCIe
- 실제 DDR3 PHY
- RISC-V Linux
- 전체 ONNX Runtime
- 전체 모델 cycle-accurate 실행
- 전력·열 실측
- 실제 FPGA 물리 처리량

장기 방향은 유지하되 이번 연구에서는 제외한다.

## 필수 비교 구조

- A: 단일 DDR3 직접 공급
- B: 다중 DDR3 직접 공급
- C: 메모리 FPGA + 다중 DDR3 + 단일 링크
- D: 메모리 FPGA + 다중 DDR3 + 다중 링크
- E: D + 이중 버퍼/prefetch

## 최종 산출물

- 재현 가능한 저장소
- 플러그인 정책 API
- CLI
- GUI
- RTL과 공동 시뮬레이터
- 전체 테스트
- 구조 A~E 비교 데이터
- 논문용 SVG/PDF/CSV
- 발표용 PNG/애니메이션 또는 단계별 화면
- 설계 검증 보고서
- 릴리스 ZIP
