PYTHON ?= python3

.PHONY: demo test online audit
demo:
	$(PYTHON) demo.py

online:
	$(PYTHON) cartpole.py

test:
	sbcl --noinform --no-sysinit --no-userinit --script tests/core.lisp
	$(PYTHON) -m unittest discover -s tests -v

audit:
	$(PYTHON) tools/check_export.py
