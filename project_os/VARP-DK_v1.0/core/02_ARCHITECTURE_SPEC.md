# Architecture Specification

## 1. 소프트웨어 계층

```text
Experiment YAML
  ↓
Experiment Manager
  ├─ workload plugin
  ├─ queue policy plugin
  ├─ mapping policy plugin
  ├─ prefetch policy plugin
  └─ hardware configuration
  ↓
SpinalHDL elaboration / cached RTL
  ↓
Verilator C++ model
  ↔ DRAMsim3 adapter
  ↓
raw event log + counters
  ↓
validation + evidence generator
  ↓
CSV / report / SVG / PDF / PNG / waveform
```

## 2. RTL 계층

### Main FPGA side

- workload/request source
- command queue
- optional NPU consumption model
- chip-link requester
- weight FIFO
- starvation counter
- completion tracker

### Memory FPGA side

- chip-link responder
- request queue
- queue policy
- address/channel mapper
- burst splitter
- optional prefetcher
- DRAM request port
- response reorder buffer
- metrics counters

### DDR model

DRAMsim3가 다음을 담당한다.

- ACT/READ/PRE timing
- bank/row 상태
- refresh
- request completion
- row hit/miss
- channel utilization

## 3. 정책 플러그인

### QueuePolicy

필수 API 개념:

- `canAccept`
- `push`
- `peek/select`
- `pop`
- `occupancy`
- `starvation/age metadata`

초기 구현:

- FIFO
- age-aware FIFO
- priority
- FR-FCFS 근사 정책

### AddressMapper

초기 구현:

- linear
- burst interleaved
- output-channel partition
- lane-affine
- bank-aware

### PrefetchPolicy

초기 구현:

- none
- sequential-next-tile
- fixed-distance
- adaptive threshold

### WorkloadPlugin

초기 구현:

- sequential
- random
- attention output 1024×1152
- lm_head logical tile 1152×4096
- MLP expansion 1152×6912

## 4. 칩 간 링크 모델

파라미터:

- link count
- width bits
- clock MHz
- fixed latency cycles
- header bytes
- FIFO depth
- credit return latency
- optional CRC/error injection

측정:

- payload efficiency
- link wait cycles
- queue delay
- head-of-line blocking
- reorder delay

## 5. 시간 모델

최소 두 클록 도메인:

- main FPGA/NPU clock
- memory FPGA/link clock
- DRAMsim3 memory clock

C++ harness가 공통 simulation time을 진행한다.

## 6. GUI

GUI는 CLI와 동일한 Python API를 사용한다.

탭:

- Environment
- Workload
- Architecture
- Policies
- Run
- Sweep
- Results
- Waveform
- Evidence
- Logs
