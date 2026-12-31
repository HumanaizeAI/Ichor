BLOOD := .tools/blood/blood
OBSCURA ?= $(CURDIR)/.tools/obscura/obscura
# Override BIN to build beside someone else's binary: make check BIN=/tmp/mine
BIN ?= ichor
BENCH_JSON ?= .tools/bench.json
LIVE_BIN := .tools/ichor-live
# Run by scripts/gate.py, which fails on any skipped or missing test and records failures.
SUITES := cli mcp server features worker identity
LIVE_SUITES := live platform
AUTOMATION := $(patsubst %,benchmarks/%.cjs,browser load runtime http report)
# Builds, tests and benchmarks run one at a time, even under make -j.
.NOTPARALLEL:
.PHONY: setup setup-oracle build static bench-self-test lint check parity bench live check-live

setup:
	./scripts/bootstrap

# Obscura 0.3.0, used only by parity and bench.
setup-oracle:
	./scripts/bootstrap-obscura

build:
	$(BLOOD) --frozen build --offline -o "$(BIN)"

# Hazards, required test names and the Blood tests.
static:
	$(BLOOD) --frozen check --offline
	$(BLOOD) --frozen lint --dead --offline
	python3 scripts/test_gate.py
	python3 scripts/gate.py

# Offline checks of the automation benchmarks. NODE_PATH is unset because they may use only Node's own modules.
bench-self-test: $(AUTOMATION)
	@node -e 'process.exit(parseInt(process.versions.node) < 22 ? 1 : 0)' || { echo "benchmark self-tests need Node 22 or later on PATH" >&2; exit 1; }
	@for file in $(AUTOMATION); do echo "== $$file --self-test"; env -u NODE_PATH node $$file --self-test || exit 1; done

# The whole offline gate, with every regression test run once.
lint: bench-self-test static build
	CLI_BIN="$(BIN)" python3 scripts/gate.py run $(SUITES)
	CLI_BIN="$(BIN)" python3 tests/html_mismatches.py
	CLI_BIN="$(BIN)" python3 tests/coverage.py

check: lint

parity: build
	@test -x "$(OBSCURA)" || { echo "parity needs Obscura 0.3.0 at $(OBSCURA), or set OBSCURA=PATH" >&2; exit 1; }
	CLI_BIN="$(BIN)" python3 tests/cli.py --compare "$(OBSCURA)"

bench:
	@test -x "$(OBSCURA)" || { echo "bench needs Obscura 0.3.0 at $(OBSCURA), or set OBSCURA=PATH" >&2; exit 1; }
	$(BLOOD) --frozen build --release --offline -o .tools/bench
	python3 benchmarks/run.py --candidate .tools/bench --reference "$(OBSCURA)" --json "$(BENCH_JSON)"

# Opt-in V8 build. make lint and make check never run these.
live:
	./scripts/build-live
	@test -x $(LIVE_BIN) || { echo "scripts/build-live did not produce $(LIVE_BIN)" >&2; exit 1; }

check-live:
	@command -v node >/dev/null || { echo "check-live needs node on PATH, because tests/platform.py compares with it" >&2; exit 1; }
	$(MAKE) live
	CLI_BIN=$(LIVE_BIN) python3 scripts/gate.py run $(LIVE_SUITES)
