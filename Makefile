BLOOD := .tools/blood/blood
OBSCURA ?= $(CURDIR)/.tools/obscura/obscura
# Override BIN to build beside someone else's binary: make check BIN=/tmp/mine
BIN ?= ichor
.PHONY: setup build lint check parity

setup:
	./scripts/bootstrap

build:
	$(BLOOD) --frozen build --offline -o "$(BIN)"

lint:
	$(BLOOD) --frozen check --offline
	$(BLOOD) --frozen lint --dead --offline
	python3 scripts/test_gate.py
	python3 scripts/gate.py

check: lint build
	CLI_BIN="$(BIN)" python3 tests/cli.py
	CLI_BIN="$(BIN)" python3 tests/html_mismatches.py

parity: build
	@test -x "$(OBSCURA)" || { echo "parity needs Obscura 0.3.0 at $(OBSCURA), or set OBSCURA=PATH" >&2; exit 1; }
	CLI_BIN="$(BIN)" python3 tests/cli.py --compare "$(OBSCURA)"
