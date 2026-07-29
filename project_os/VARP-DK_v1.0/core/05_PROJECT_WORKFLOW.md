# Project Workflow

## 순차 흐름

1. Intake와 baseline
2. 개발환경 고정
3. 연구 가설·아키텍처 동결
4. 정책 플러그인 계약
5. RTL 단위 모듈
6. DRAMsim3 공동 시뮬레이션
7. Workbench CLI
8. GUI
9. 실험 매트릭스
10. 전체 검증
11. Evidence 생성
12. 논문·발표 자산
13. Release

## 서브에이전트 운영

Chief Researcher가 각 Goal의 owner를 지정한다.

- 구현 agent는 자기 결과를 검증 완료로 선언하지 못한다.
- Verification agent가 독립 검증한다.
- Research Skeptic이 주장 강도를 검사한다.
- Evidence Engineer가 재현성을 확인한다.
- QA/Release agent만 릴리스 통과를 선언한다.

## 실패 처리

- 1차: 자동 진단 및 재시도
- 2차: 최소 재현 케이스 생성
- 3차: 우회 구현 또는 범위 축소
- 4차: blocker report

사소한 설계 선택은 질문하지 않는다.
