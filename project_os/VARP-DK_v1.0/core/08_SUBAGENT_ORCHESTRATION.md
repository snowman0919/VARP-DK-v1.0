# Subagent Orchestration

## 기본 규칙

- 한 Goal에 owner 1명, reviewer 1명 이상
- 공유 파일 충돌을 줄이기 위해 담당 경계를 명시
- handoff template 사용
- 결과는 commit 또는 patch 단위
- 각 agent는 Evidence Gate를 스스로 통과 선언하지 않음

## 권장 배치

- Chief Researcher: 우선순위, 범위, 통합
- System Architect: 인터페이스와 모델
- RTL Engineer: SpinalHDL
- Memory Architect: DDR 정책·실험
- Simulation Engineer: Verilator/DRAMsim3
- Verification Engineer: test·formal-like assertions
- Workbench Engineer: CLI, experiment manager
- GUI Engineer: PySide6
- Evidence Engineer: metrics·figures
- Research Skeptic: 반례·주장 강도
- Paper Engineer: 논문 자산
- Documentation Engineer: 사용자 문서
- QA/Release Engineer: 전체 검증·릴리스

## 병렬화 가능

- RTL 단위모듈과 workload generator
- GUI skeleton과 CLI
- 문서와 테스트 fixture
- plotting과 experiment schema

## 병렬화 금지

- command schema 확정 전 producer/consumer 구현
- metric 정의 확정 전 plot 구현
- baseline 미통과 상태에서 구조 sweep
