# VARP-DK v1.0

Virtual Accelerator Research Platform Development Kit

이 개발 키트는 **온디바이스용 저비용·고효율 LLM 가속기의 메모리 아키텍처를 사전 실리콘 단계에서 설계·검증·비교하는 RTL 기반 연구 워크벤치**를 Codex와 서브에이전트가 순차적으로 구축하도록 안내하는 프로젝트 운영 문서 집합이다.

## 이번 범위

이번 목표는 전체 RISC-V ONNX 가속기를 완성하는 것이 아니다. 방향성은 유지하되 연구 크기를 줄여 다음 폐루프를 완성한다.

```text
LLM projection workload
→ SpinalHDL 메모리 서브시스템 RTL
→ Verilator 주기 시뮬레이션
→ DRAMsim3 DDR3 timing
→ 정책·채널·링크 sweep
→ 정량 evidence
→ 논문·발표 에셋
```

핵심 연구 질문:

> 별도 메모리 제어 FPGA, 다채널 DDR3, 칩 간 링크를 사용할 때 온디바이스에서 측정된 대표 투영 연산 지연시간을 만족하기 위한 최소 채널 수·링크 대역폭·큐·prefetch 조건은 무엇인가?

## 시작 방법

1. 새 Git 저장소를 만든다.
2. 이 키트의 전체 내용을 새 저장소의 `project_os/` 아래에 복사한다.
3. `MASTER_ORCHESTRATOR_PROMPT.md` 전체를 Codex Goal에 전달한다.
4. Codex가 `START_HERE.md`와 순차 Goal을 읽고 서브에이전트를 배치하도록 한다.
5. 각 Goal은 Evidence Gate를 통과하기 전 완료로 인정하지 않는다.

## 권장 명령 계약

최종 구현 저장소는 다음 명령을 제공해야 한다.

```bash
make doctor
make bootstrap
make smoke
make test
make test-all
make rtl
make native
make run CONFIG=...
make sweep
make validate
make evidence
make gui
make release
make reproduce
```

## 디렉터리

- `core/`: 프로젝트 헌장, 아키텍처, 연구 규칙
- `agents/`: 서브에이전트 역할 프롬프트
- `goals/`: 순차 구현 Goal
- `checklists/`: 품질·증거·릴리스 검사표
- `templates/`: 보고서와 handoff 양식
- `experiment_specs/`: 실험 설계
- `configs/`: 예시 설정
- `prompts/`: 실제 Codex 투입 프롬프트

## 절대 원칙

- 기존 HDL·데이터 저장소는 읽기 전용이다.
- 측정값, RTL 시뮬레이션값, DRAM 시뮬레이션값, 모델 계산값을 구분한다.
- 실제 PCB·실제 DDR3·실제 FPGA 물리 검증으로 과장하지 않는다.
- 실패·미달 결과를 숨기지 않는다.
- 코드 작성이 아니라 **재현 가능한 증거 생성**이 완료 조건이다.
