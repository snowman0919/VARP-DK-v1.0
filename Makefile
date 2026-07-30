BOOTSTRAP_PYTHON ?= python3
PYTHON ?= $(CURDIR)/.venv/bin/python
PYTHONPATH := $(CURDIR)/src
G00_RUN_ID ?= g00-baseline
G00_SEED ?= 1
G02_RUN_ID ?= g02-architecture-lock
G03_RUN_ID ?= g03-policy-sdk
G04_RUN_ID ?= g04-memory-fpga
G05_RUN_ID ?= g05-chip-link
G06_RUN_ID ?= g06-dramsim-cosim
G07_RUN_ID ?= g07-workload-reference
CONFIG ?= configs/examples/g08_reference.json
PLAN ?= configs/experiments/g08_cli_sweep.json
WORKBENCH_RUN_ID ?= g08-reference
EVIDENCE_OUTPUT ?= results/workbench/exports/$(WORKBENCH_RUN_ID)
CMAKE ?= $(CURDIR)/.venv/bin/cmake
CTEST ?= $(CURDIR)/.venv/bin/ctest
NINJA ?= $(CURDIR)/.venv/bin/ninja
DRAMSIM3_ROOT ?= $(CURDIR)/build/deps/DRAMsim3

.PHONY: doctor gui-doctor bootstrap bootstrap-gui gui gui-smoke smoke test test-all g00 validate-g00 g01 validate-g01 g02 validate-g02 g03 validate-g03 g04-rtl g04 validate-g04 g05-rtl g05 validate-g05 g06-rtl g06-adapter g06 validate-g06 g07 validate-g07 g08 record-g08 validate-g08 record-g09 validate-g09 g10 g10-native-adapter validate-g10 run sweep validate evidence reproduce-g08 rtl native dramsim3 contract-python contract-native contract-scala contract-check schema-generate schema-check plugin-generate plugin-rtl plugin-check reproduce

doctor:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m varp.doctor --strict

gui-doctor:
	QT_QPA_PLATFORM=offscreen PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m varp.doctor --gui

bootstrap:
	$(BOOTSTRAP_PYTHON) scripts/bootstrap.py

bootstrap-gui:
	$(PYTHON) scripts/bootstrap_gui.py

gui:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m varp.gui

gui-smoke:
	QT_QPA_PLATFORM=offscreen QT_STYLE_OVERRIDE=Fusion QT_SCALE_FACTOR=1 QT_FONT_DPI=96 LC_ALL=C PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m varp.gui_smoke

test:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m unittest discover -s tests -v

rtl:
	sbt "testOnly varp.BootstrapProbeSpec varp.ContractParitySpec"

native:
	$(CMAKE) -S . -B build/cmake -G Ninja -DCMAKE_MAKE_PROGRAM=$(NINJA) -DCMAKE_BUILD_TYPE=Release -DCMAKE_POLICY_VERSION_MINIMUM=3.5 -DDRAMSIM3_ROOT=$(DRAMSIM3_ROOT) -DTHERMAL=OFF -DCMD_TRACE=OFF -DADDR_TRACE=OFF
	$(CMAKE) --build build/cmake --target varp_native_probe varp_contract_probe
	$(CTEST) --test-dir build/cmake --verbose

dramsim3:
	$(CMAKE) -S . -B build/cmake -G Ninja -DCMAKE_MAKE_PROGRAM=$(NINJA) -DCMAKE_BUILD_TYPE=Release -DCMAKE_POLICY_VERSION_MINIMUM=3.5 -DDRAMSIM3_ROOT=$(DRAMSIM3_ROOT) -DTHERMAL=OFF -DCMD_TRACE=OFF -DADDR_TRACE=OFF
	$(CMAKE) --build build/cmake --target dramsim3

smoke: test native rtl

test-all: smoke dramsim3

g00:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m varp.g00 run --run-id $(G00_RUN_ID) --seed $(G00_SEED)

validate-g00:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m varp.g00 validate --run-id $(G00_RUN_ID)

g01:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m varp.g01 run

validate-g01:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m varp.g01 validate

g02:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m varp.g02 run --run-id $(G02_RUN_ID)

validate-g02:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m varp.g02 validate --run-id $(G02_RUN_ID)

g03:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m varp.g03 run --run-id $(G03_RUN_ID)

validate-g03:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m varp.g03 validate --run-id $(G03_RUN_ID)

g04-rtl:
	sbt "testOnly varp.MemoryFpgaSpec"

g04:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m varp.g04 run --run-id $(G04_RUN_ID)

validate-g04:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m varp.g04 validate --run-id $(G04_RUN_ID)

g05-rtl:
	sbt "testOnly varp.ChipLinkSpec"

g05:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m varp.g05 run --run-id $(G05_RUN_ID)

validate-g05:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m varp.g05 validate --run-id $(G05_RUN_ID)

g06-rtl:
	sbt "testOnly varp.G06CosimTopSpec" "runMain varp.cosim.GenerateG06CosimTop build/g06-rtl"

g06-adapter:
	$(CMAKE) -S . -B build/g06-adapter -G Ninja -DCMAKE_MAKE_PROGRAM=$(NINJA) -DCMAKE_BUILD_TYPE=Release -DCMAKE_POLICY_VERSION_MINIMUM=3.5 -DDRAMSIM3_ROOT=$(DRAMSIM3_ROOT) -DTHERMAL=OFF -DCMD_TRACE=ON -DADDR_TRACE=OFF
	$(CMAKE) --build build/g06-adapter --target varp_g06_adapter_test
	$(CTEST) --test-dir build/g06-adapter -R varp_g06_adapter_test --output-on-failure

g10-native-adapter:
	$(CMAKE) -S . -B build/g10-native-adapter -G Ninja -DCMAKE_MAKE_PROGRAM=$(NINJA) -DCMAKE_BUILD_TYPE=Release -DCMAKE_POLICY_VERSION_MINIMUM=3.5 -DDRAMSIM3_ROOT=$(CURDIR)/build/deps/DRAMsim3-g10 -DVARP_G10_DRAMSIM_INSTRUMENTATION=ON -DTHERMAL=OFF -DCMD_TRACE=OFF -DADDR_TRACE=OFF
	$(CMAKE) --build build/g10-native-adapter --target varp_g10_adapter_test varp_g10_workload_test varp_g10_manager_core_test varp_g10_dramsim_instrumentation_test varp_g10_evidence_writer_test
	$(CTEST) --test-dir build/g10-native-adapter -R 'varp_g10_(adapter|workload|manager_core|dramsim_instrumentation|evidence_writer)_test' --output-on-failure

g06:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m varp.g06 run --run-id $(G06_RUN_ID)

validate-g06:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m varp.g06 validate --run-id $(G06_RUN_ID)

g07:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m varp.g07 run --run-id $(G07_RUN_ID)

validate-g07:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m varp.g07 validate --run-id $(G07_RUN_ID)

run:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m varp.cli run $(CONFIG) --run-id $(WORKBENCH_RUN_ID) --json

sweep:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m varp.cli sweep $(PLAN) --json

validate:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m varp.cli validate $(WORKBENCH_RUN_ID) --json

evidence:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m varp.cli evidence $(WORKBENCH_RUN_ID) --output $(EVIDENCE_OUTPUT) --json

reproduce-g08:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m varp.cli reproduce $(WORKBENCH_RUN_ID) --json

g08: run sweep validate evidence reproduce-g08

record-g08:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m varp.g08 run

validate-g08:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m varp.g08 validate

record-g09:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m varp.g09 run

validate-g09:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m varp.g09 validate

g10:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m varp.g10 run

validate-g10:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m varp.g10 validate

contract-python:
	$(PYTHON) scripts/generate_contract.py --check
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m unittest tests.test_contract -v

contract-native:
	$(CMAKE) -S . -B build/cmake -G Ninja -DCMAKE_MAKE_PROGRAM=$(NINJA) -DCMAKE_BUILD_TYPE=Release -DCMAKE_POLICY_VERSION_MINIMUM=3.5 -DDRAMSIM3_ROOT=$(DRAMSIM3_ROOT) -DTHERMAL=OFF -DCMD_TRACE=OFF -DADDR_TRACE=OFF
	$(CMAKE) --build build/cmake --target varp_contract_probe
	build/cmake/varp_contract_probe

contract-scala:
	sbt "testOnly varp.ContractParitySpec"

contract-check: contract-python contract-native contract-scala

schema-generate:
	$(PYTHON) scripts/generate_contract.py

schema-check:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m varp.schema_check

plugin-generate:
	$(PYTHON) scripts/generate_plugin_inventory.py

plugin-rtl:
	sbt "testOnly varp.PolicyRtlSpec"

plugin-check:
	$(PYTHON) scripts/generate_plugin_inventory.py --check
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m varp.plugin_check

reproduce: bootstrap test g00 validate-g00 g01 validate-g01 g02 validate-g02 g03 validate-g03 g04 validate-g04 g05 validate-g05 g06 validate-g06 g07 validate-g07 g08
