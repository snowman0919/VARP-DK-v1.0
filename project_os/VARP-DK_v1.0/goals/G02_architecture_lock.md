# G02 — Architecture and Schema Lock

## 목표

RTL·C++·Python이 공유할 request, response, config와 metric 계약을 동결한다.

## 산출물

- architecture.md
- request schema
- experiment schema
- metric schema
- clock model
- plugin APIs
- diagram

## Gate

세 언어의 generated/validated schema가 일치해야 한다.
