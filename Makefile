PYTHON ?= python3
.PHONY: trainer doctor test audit

trainer:
	bash scripts/bes-project

doctor:
	bash scripts/bes-doctor

test:
	bash scripts/bes-test --core
	$(PYTHON) -m unittest discover -s tests
	$(PYTHON) -m unittest discover -s scripts/tpg_research

audit:
	$(PYTHON) tools/check_export.py
