BLOOD := .tools/blood/blood
OBSCURA ?= $(CURDIR)/.tools/obscura/obscura
# Override BIN to build beside someone else's binary: make check BIN=/tmp/mine
BIN ?= ichor
BENCH_JSON ?= .tools/bench.json
LIVE_BIN := .tools/ichor-live
# Extra flags for scripts/build-live, such as --static-v8.
LIVE_FLAGS ?=
# In the order they run. livebrowser is browser.cjs --live. load is the heaviest, so it goes last.
BROWSER_BENCHES := browser livebrowser runtime http queries load
AUTOMATION := $(patsubst %,benchmarks/%.cjs,$(filter-out livebrowser,$(BROWSER_BENCHES)) report)
# Every script whose self-test runs in the gate. A missing one fails.
SELF_TESTS := $(AUTOMATION) benchmarks/playwright.cjs benchmarks/obstacle.cjs \
              benchmarks/profile-cold.cjs benchmarks/profile-dom.cjs benchmarks/profile-frameworks.cjs benchmarks/profile-runtime.cjs \
              benchmarks/course.cjs
# Builds, tests and benchmarks run one at a time, even under make -j.
.NOTPARALLEL:
.PHONY: setup setup-oracle build static bench-self-test lint check parity bench bench-browser live check-live lint-live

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
bench-self-test: $(SELF_TESTS) benchmarks/losses.py benchmarks/peers.py
	python3 benchmarks/losses.py --self-test
	python3 benchmarks/peers.py --self-test
	@node -e 'process.exit(parseInt(process.versions.node) < 22 ? 1 : 0)' || { echo "benchmark self-tests need Node 22 or later on PATH" >&2; exit 1; }
	@for file in $(SELF_TESTS); do echo "== $$file --self-test"; env -u NODE_PATH node $$file --self-test || exit 1; done

# The whole offline gate, with every regression test run once. scripts/gate.py lists the suites, fails on any
# skipped or missing test and records failures.
lint: bench-self-test static build
	CLI_BIN="$(BIN)" python3 scripts/gate.py run
	CLI_BIN="$(BIN)" python3 tests/html_mismatches.py
	CLI_BIN="$(BIN)" python3 scripts/gate.py parity

check: lint

parity: build
	@test -x "$(OBSCURA)" || { echo "parity needs Obscura 0.3.0 at $(OBSCURA), or set OBSCURA=PATH" >&2; exit 1; }
	CLI_BIN="$(BIN)" python3 tests/cli.py --compare "$(OBSCURA)"

bench:
	@test -x "$(OBSCURA)" || { echo "bench needs Obscura 0.3.0 at $(OBSCURA), or set OBSCURA=PATH" >&2; exit 1; }
	$(BLOOD) --frozen build --release --offline -o .tools/bench
	python3 benchmarks/run.py --candidate .tools/bench --reference "$(OBSCURA)" --json "$(BENCH_JSON)"

# Ichor against Obscura, one engine at a time. A script with failed rows still saves them, so the rest runs
# and the target fails at the end. One that saves nothing stops it. Results are published only as a full set.
bench-browser: $(AUTOMATION)
	@test -x .tools/obscura/obscura || { echo "bench-browser needs Obscura 0.3.0, run make setup-oracle" >&2; exit 1; }
	$(BLOOD) --frozen build --release --offline -o .tools/bench
	./scripts/build-live --release $(LIVE_FLAGS) -o $(LIVE_BIN)
	@out=.tools/bench-browser; failed=; rm -rf $$out && mkdir -p $$out || exit 1; \
	for name in $(BROWSER_BENCHES); do \
		echo "== $$name"; \
		case $$name in livebrowser) script="browser.cjs --live" ;; *) script=$$name.cjs ;; esac; \
		node benchmarks/$$script --runs 7 --json $$out/$$name.json || failed="$$failed $$name"; \
		test -s $$out/$$name.json || { echo "bench-browser: $$name saved no results" >&2; exit 1; }; \
	done; \
	node benchmarks/report.cjs $(BROWSER_BENCHES:%=.tools/bench-browser/%.json) > $$out/browser.html || exit 1; \
	mv $$out/* benchmarks/results/ || exit 1; \
	test -z "$$failed" || { echo "bench-browser: failed rows in$$failed" >&2; exit 1; }

# Opt-in V8 build. make lint and make check never run these.
live:
	./scripts/build-live $(LIVE_FLAGS)
	@test -x $(LIVE_BIN) || { echo "scripts/build-live did not produce $(LIVE_BIN)" >&2; exit 1; }

lint-live: check-live

check-live:
	@command -v node >/dev/null || { echo "check-live needs node on PATH, because tests/platform.py compares with it" >&2; exit 1; }
	$(MAKE) live
	./scripts/build-live --test $(LIVE_FLAGS)
	CLI_BIN=$(LIVE_BIN) python3 scripts/gate.py run --live
	CLI_BIN=$(LIVE_BIN) python3 scripts/gate.py parity --live
