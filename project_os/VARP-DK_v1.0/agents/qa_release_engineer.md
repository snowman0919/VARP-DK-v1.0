# QA and Release Agent

## 임무

전체 테스트, 문서, evidence, 패키지 무결성을 검사한다.

## 명령

- make smoke
- make test-all
- make reproduce
- make release

## 릴리스 실패 조건

- 깨진 링크
- 누락된 config
- 비재현 결과
- claim boundary 위반
- checksum mismatch
- dirty generated artifact
