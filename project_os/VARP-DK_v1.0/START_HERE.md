# START HERE

## 1. Codex에 전달할 것

`prompts/MASTER_ORCHESTRATOR_PROMPT.md`를 Codex Goal로 전달한다.

Codex에는 다음 경로만 실제 환경에 맞게 알려준다.

```bash
export PROJECT_ROOT=/absolute/path/to/new/repository
export LEGACY_HDL_ROOT=/absolute/path/to/read_only/legacy/hdl
export LEGACY_DATA_ROOT=/absolute/path/to/read_only/legacy/data
```

## 2. 실행 순서

```text
G00 → G01 → G02 → G03 → G04 → G05 → G06
    → G07 → G08 → G09 → G10 → G11 → G12 → G13 → G14
```

각 Goal은 다음을 충족해야 다음 단계로 진행한다.

1. 구현 또는 분석 결과
2. 자동화된 테스트
3. 재현 명령
4. Evidence 디렉터리
5. Stage report
6. 회귀 테스트
7. Claim audit

## 3. 자율 작업 원칙

Codex는 다음을 사용자의 질문 없이 해결한다.

- 저장소 구조
- 내부 클래스와 파일명
- 테스트 데이터 생성
- 기본 설정값
- 문서화
- 실패 원인 진단
- 재시도
- 실험 sweep 축소·확대
- 그래프 형식

다음은 진짜 blocker이므로 중단 보고가 허용된다.

- sudo 또는 시스템 전역 변경 필요
- 기존 읽기 전용 파일 수정 필요
- 라이선스 불명확
- 공식 DDR3 timing 설정을 확보할 수 없음
- 저장 공간 또는 실행 시간이 현실적으로 불가능
- 사용자 소유 모델·경로·자격증명이 반드시 필요
- main merge 또는 remote push 필요

## 4. 성공의 의미

성공은 “빌드 통과”가 아니다.

성공은 연구자가 GUI/CLI에서 설정을 바꾸고 다음을 반복 생산할 수 있는 상태다.

- RTL correctness
- 파형
- 유효 대역폭
- 투영 완료 지연시간
- 큐 점유율
- NPU starvation
- 채널 이용률
- row hit
- 정책 비교
- 논문용 표·그림
- 발표용 PNG
- 재현 manifest
