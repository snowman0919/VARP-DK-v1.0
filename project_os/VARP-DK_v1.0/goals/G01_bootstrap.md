# G01 — Reproducible Bootstrap

## 목표

x86-64 Linux에서 재현 가능한 SpinalHDL·Verilator·DRAMsim3·Python 환경을 만든다.

## 구현

- Makefile
- pyproject/venv
- build.sbt
- CMake/Ninja
- DRAMsim3 fixed commit
- doctor
- bootstrap
- version lock
- GUI doctor

## 테스트

깨끗한 build directory에서 smoke를 통과한다.
