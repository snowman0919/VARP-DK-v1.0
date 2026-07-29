PYTHON ?= python3
PYTHONPATH := $(CURDIR)/src
G00_RUN_ID ?= g00-baseline
G00_SEED ?= 1

.PHONY: doctor smoke test g00 validate reproduce

doctor:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m varp.g00 doctor

smoke:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m unittest tests.test_g00.G00UnitTest.test_cpu_reference -v

test:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m unittest discover -s tests -v

g00:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m varp.g00 run --run-id $(G00_RUN_ID) --seed $(G00_SEED)

validate:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m varp.g00 validate --run-id $(G00_RUN_ID)

reproduce: test g00 validate
