#!/usr/bin/env python3
"""Inventory recorded Ichor latency losses. Reads saved results only, never starts an engine."""
import argparse
import hashlib
import json
import math
import random
import re
from collections import Counter
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
DRAWS = 5000
PHASES = ("navigate", "focus", "type", "click", "read")


def valid(x):
    return type(x) in (float, int) and math.isfinite(x) and x >= 0


def stats(xs):
    return dict(n=len(xs), median_ms=median(xs), p95_ms=sorted(xs)[math.ceil(.95 * len(xs)) - 1],
                range_ms=[min(xs), max(xs)])


def compare(a, b, paired, block, seed):
    """Resample whole rounds where the runners time the same input in the same trial."""
    if len(a) != len(b) or not a or len(a) % block:
        raise ValueError("Incomplete rounds")
    n = len(a) // block
    rng = random.Random(seed)
    rounds = range(n)

    def draw(xs, ids):
        if block == 1:
            return median(xs[i] for i in ids)
        return median(x for i in ids for x in xs[i * block:(i + 1) * block])

    result = dict(ichor=stats(a), reference=stats(b), delta_ms=round(median(a) - median(b), 12),
                  paired=paired, samples_per_round=block, ci95_ms=None)
    if n > 1:
        diffs = []
        for _ in range(DRAWS):
            ids = rng.choices(rounds, k=n)
            diffs.append(draw(a, ids) - draw(b, ids if paired else rng.choices(rounds, k=n)))
        diffs.sort()
        result["ci95_ms"] = [round(diffs[math.ceil(p * DRAWS) - 1], 12) for p in (.025, .975)]
    return result


def candidate(data):
    versions = data.get("versions", {})
    match = re.search(r"sha256 ([a-f0-9]+)", versions.get("Ichor") or "")
    sha = (data.get("binaries", {}).get("candidate", {}).get("sha256")
           or data.get("sha256", {}).get("Ichor") or versions.get("ichor_sha256")
           or next((r.get("binary_sha256") for r in data.get("engines", []) if r["engine"] == "Ichor"), None)
           or (match and match[1]))
    return sha[:12] if sha else None


def rows(data):
    if "cases" in data or "pages" in data:
        for task, entry in data.get("cases", data.get("pages")).items():
            for key, engine in (("candidate", "Ichor"), ("reference", "Obscura")):
                if key not in entry:
                    continue
                side = entry[key]
                good = [s for s in side["samples"] if "failure" not in s]
                yield dict(task=task, engine=engine, attempts=side["runs"], passed=len(good),
                           requested=data.get("runs", data.get("pairs")), samples_ms=[s["wall_ms"] for s in good],
                           errors=[k for k, count in side["failures"].items() if count],
                           median_ms=side.get("wall_ms", {}).get("median"),
                           diagnostics={k: [s[k] for s in good if k in s] for k in ("cpu_ms", "server_ms")})
    elif "engines" in data:
        for r in data["engines"]:
            yield dict(r, task=data["task"])
    else:
        yield from data["rows"]


def profile_rows(data):
    """Keep instrumented totals and differences of controls separate from benchmark scores."""
    stages = {}
    for row in data["rows"]:
        if "trials" in row:
            # Runtime keeps the warmup. Failure of any control invalidates the full trial series.
            trials = [t for t in row["trials"] if t["trial"] != 0]
            if row["failures"] or not trials or any(t["phases"] is None for t in trials):
                yield dict(task=row["task"], engine="both", failed=row["failures"], samples_ms=[])
                continue
            for engine in ("Ichor", "Obscura"):
                def values(field):
                    return [t["phases"][engine][field] for t in trials]
                phases = {k: values(k) for k in trials[0]["phases"][engine] if k != "last_byte"}
                for stage in ("minimal", "markup", "ready"):
                    phases[stage + "_control"] = [t["raw"][engine][stage]["ms"] for t in trials]
                yield dict(task=row["task"], engine=engine, samples_ms=values("last_byte"),
                           profile=phases, passed=len(trials), requested=row["runs"])
            continue
        if "observations" in row:
            raw = row["observations"]
            if "names" in data:  # Grouped DOM operations, measured by the page clock.
                good = [s for s in raw if isinstance(s, list) and len(s) == len(data["names"])
                        and all(isinstance(n, (int, float)) and math.isfinite(n) and n >= 0 for n in s)]
                phases = {k: [s[i] for s in good] for i, k in enumerate(data["names"])}
                yield dict(task="dom-build", engine=row["engine"], samples_ms=list(map(sum, good)),
                           warmup=row["warmup"], passed=len(good), profile=phases)
                continue
            good = [s for s in raw if valid(s.get("ms")) and "error" not in s]
            phases = {k: [s["phases"][i] for s in good] for i, k in enumerate(data["phaseNames"])}
            yield dict(task=row["task"], engine=row["engine"], samples_ms=[s["ms"] for s in good],
                       warmup=row["warmup"], passed=len(good), profile=phases)
            continue
        # Framework stages are cumulative. Also compare stage increments in the same round.
        task, engine, stage = row["task"], row["engine"], row["stage"]
        samples = [s.get("ms") for s in row["samples"]]
        phases = {}
        if row.get("total_ms"):
            stages[task, engine, stage] = samples
            if row.get("minus"):
                prev = stages[task, engine, row["minus"]]
                phases[stage + " minus " + row["minus"]] = [v - u for v, u in zip(samples, prev)]
        yield dict(task=task, engine=engine, stage=stage, samples_ms=samples, profile=phases,
                   warmup="passed" if valid(row["warmup"].get("ms")) else "failed", passed=row["passed"])


def checked(row, runs):
    raw = row.get("samples_ms", row.get("samples", []))
    skipped = row.get("skipped", row.get("skipped_runs", 0))
    requested = row.get("requested", runs)
    attempts = row.get("attempts", requested - skipped if requested is not None else len(raw))
    passed = row["passed"]
    reasons = []
    if row.get("errors") or row.get("failure") or row.get("outcome", "passed") != "passed":
        reasons.append("engine error")
    if "Runtime.evaluate: page JavaScript is not supported" in row.get("errors", []):
        reasons.append("page JavaScript unsupported")
    if row.get("warmup", "passed") != "passed":
        reasons.append("warmup incomplete")
    if passed != attempts or skipped or (requested is not None and attempts != requested):
        reasons.append("incomplete attempts")
    if (not raw or len(raw) != passed or not all(map(valid, raw))
            or ("profile" not in row and not valid(row.get("median_ms")))):
        reasons.append("missing or invalid timing")
    if reasons:
        # Raw error strings may contain page data. Keep counts and refer to the source row.
        return None, dict(attempts=attempts, passed=passed, failed=attempts - passed, skipped=skipped,
                          reasons=reasons)
    return raw, None


def analyze(name, data, report):
    groups = {}
    profile = Path(name).name.startswith("profile-")
    for row in profile_rows(data) if profile else rows(data):
        if row.get("engine") == "both":
            report["failures"].append(dict(file=name, task=row["task"], failed=row["failed"]))
            report["unmeasured"].append(dict(file=name, task=row["task"], reason="failed controls"))
            continue
        group = groups.setdefault((row["task"], row.get("stage")), {})
        engine = row["engine"]
        if engine in group:
            raise ValueError(f"Duplicate {name} {row['task']} {engine}")
        samples, error = checked(row, data.get("runs"))
        if error:
            report["failures"].append(dict(file=name, task=row["task"], stage=row.get("stage"),
                                           engine=engine, **error))
        group[engine] = (row, samples)

    # Sibling engines and tasks must be present in the same file. Never pool builds or machines.
    peers = {e for group in groups.values() for e in group} - {"Ichor"}
    peers.add("Obscura")
    for (task, stage), group in groups.items():
        for peer in sorted(peers):
            key = dict(file=name, task=task, against=peer, sha256_prefix=candidate(data))
            if stage:
                key["stage"] = stage
            left, a = group.get("Ichor", ({}, None))
            right, b = group.get(peer, ({}, None))
            if not a or not b or len(a) != len(b):
                missing = [e for e in ("Ichor", peer) if e not in group]
                reason = "missing " + ", ".join(missing) if missing else "failed or unequal runs"
                report["unmeasured"].append(dict(key, reason=reason))
                continue

            paired = name not in ("browser.json", "livebrowser.json", "playwright.json")
            block = 1
            if name == "load.json":
                block = 10  # load.cjs times ten batches per fresh process.
            elif "records" in data and task.startswith("warm_"):
                block = len(a) // groups["whole_session", None]["Ichor"][0]["attempts"]
            series = {"total": (a, b)}
            if profile:
                for phase in sorted(left["profile"].keys() | right["profile"].keys()):
                    series[phase] = left["profile"].get(phase, []), right["profile"].get(phase, [])
            if "engines" in data:
                for phase in PHASES:
                    series[phase] = tuple(r.get("phases", {}).get(phase, {}).get("samples_ms", [])
                                          for r in (left, right))
            for k, xs in left.get("diagnostics", {}).items():
                if xs:
                    series[k] = xs, right["diagnostics"][k]
            if "exit_median_ms" in left:
                x, y = left["exit_median_ms"], right["exit_median_ms"]
                report["summary_only"].append(dict(key, metric="exit_median_ms", ichor=x, reference=y,
                                                   delta_ms=round(x - y, 12), ci95_ms=None))
            for phase, (xs, ys) in series.items():
                if (not block or len(a) % block or len(xs) != len(a) or len(ys) != len(b)
                        or not all(map(math.isfinite if profile else valid, xs + ys))):
                    report["unmeasured"].append(dict(key, phase=phase, reason="incomplete samples"))
                    continue
                result = compare(xs, ys, paired, block, f"{name}/{task}/{peer}")
                result.update(key, phase=phase)
                if profile:
                    bucket = "profile_losses" if result["delta_ms"] > 0 else "profile_other"
                elif phase in ("cpu_ms", "server_ms"):
                    bucket = "diagnostics"
                else:
                    bucket = "losses" if result["delta_ms"] > 0 else "other"
                report[bucket].append(result)


def inventory(folder):
    report = dict(inputs={}, losses=[], other=[], failures=[], unmeasured=[], diagnostics=[], summary_only=[],
                  profile_losses=[], profile_other=[])
    seen = {}
    for path in sorted([*folder.glob("*.json"), *folder.glob("profiles/*.json"), *folder.glob("catalog/*.json")]):
        name = path.relative_to(folder).as_posix()
        raw = path.read_bytes()
        data = json.loads(raw)
        digest = hashlib.sha256(raw).hexdigest()
        source = dict(sha256=digest, ichor_sha256_prefix=candidate(data))
        report["inputs"][name] = source
        if digest in seen:
            source["duplicate_of"] = seen[digest]
            continue
        seen[digest] = name
        if data.get("diagnostic") and "engines" in data:
            report["unmeasured"].append(dict(file=name, task=data["task"], reason="trace only, no timings"))
            for row in data["engines"]:
                if row["outcome"] != "passed":
                    report["failures"].append(dict(file=name, engine=row["engine"], passed=row["passed"],
                                                   skipped=row["skipped"], requested=row["requested"]))
            continue
        if data.get("warmup_failures"):
            report["failures"].append(dict(file=name, warmup_failures=data["warmup_failures"]))
        analyze(name, data, report)
    if not seen:
        raise ValueError(f"No results in {folder}")
    report["losses"].sort(key=lambda r: -r["delta_ms"])
    report["profile_losses"].sort(key=lambda r: -r["delta_ms"])
    # Different builds can run the same task. List only tasks absent for the obstacle binary.
    focus = report["inputs"].get("obstacle.json", {}).get("ichor_sha256_prefix")
    if focus:
        current, older = set(), set()
        for row in report["losses"] + report["other"]:
            if row["phase"] == "total":
                (current if row["sha256_prefix"] == focus else older).add(row["task"])
        report["obstacle_build"] = dict(sha256_prefix=focus, tasks_without_results=sorted(older - current))
    report["method"] = [
        "Positive raw median(Ichor) minus median(peer) in ms is an observed loss, even when the interval spans zero.",
        f"Deterministic {DRAWS}-draw percentile bootstrap, seeded by file/task/peer. Resample rounds jointly for paired trials.",
        "Playwright and browser suites ran in engine blocks. Independent resampling cannot correct order bias or shared-process drift.",
        "Intervals are descriptive, especially with small samples. No multiple-comparison correction. p95 uses nearest rank.",
        "Compare within files only. Separate builds by hash. Byte-identical files count once. Timings exclude incomplete rows.",
        "Obstacle includes shutdown. Browser warm rows exclude startup. Playwright phases overlap the total and medians do not add.",
        "Chromium uses a pipe by default. Chromium CDP and both other engines use WebSockets. Chrome and Playwright have distinct obstacle wait policies.",
        "Runtime times through last output, stdin versus file URL. Timer clocks differ. Exit medians lack raw exit samples.",
        "CPU and fixture server times are diagnostic and not additive. Render checks valid PNGs, not pixel equivalence.",
        "Profiles are separate runs. Cold measures request and output boundaries. Framework and runtime increments subtract controls and can be negative.",
        "Framework total includes the specified stage. Runtime profile total ends at last byte. Trial zero excluded.",
        "No inferred phases or timings for absent workloads. See each input for validation details and original errors.",
    ]
    return report


def self_test():
    assert compare([2, 7, 4], [1, 6, 3], True, 1, "paired")["ci95_ms"] == [1, 1]
    assert compare([2, 4, 6, 8], [1, 3, 5, 7], True, 2, "blocks")["ci95_ms"] == [1, 1]
    assert compare([2, 7, 4], [1, 6, 3], False, 1, "independent")["ci95_ms"][0] < 0
    row = dict(task="a", engine="Ichor", samples=[1, 3], median_ms=2, passed=2)
    assert checked(dict(row, warmup="failed"), 2)[0] is None
    assert checked(dict(row, samples=[1, "failed"], passed=1), 2)[1]["failed"] == 1
    assert checked(dict(row, skipped_runs=1), 3)[0] is None
    with TemporaryDirectory() as tmp:
        folder = Path(tmp)
        rows = [row, dict(row, engine="Obscura", samples=[2, 2]),
                dict(row, engine="Chrome", samples=[0, 1]), dict(row, task="b", errors=["invalid"])]
        for name in ("a.json", "b.json"):
            (folder / name).write_text(json.dumps(dict(rows=rows, runs=2)))
        result = inventory(folder)
        assert result["inputs"]["b.json"]["duplicate_of"] == "a.json"
        assert [r["against"] for r in result["losses"]] == ["Chrome"]
        assert len(result["other"]) == len(result["failures"]) == 1
        assert len(result["unmeasured"]) == 2
        engines = []
        for engine, latency in (("Ichor", 2), ("Obscura", 1)):
            phase = dict(samples_ms=[latency, latency])
            engines.append(dict(engine=engine, requested=2, passed=2, outcome="passed",
                                samples_ms=[5 * latency] * 2, median_ms=5 * latency,
                                phases={k: phase for k in PHASES}))
        del engines[0]["phases"]["focus"]
        analyze("playwright.json", dict(engines=engines, task="form"), result)
        phases = [r["phase"] for r in result["losses"] if not r["paired"]]
        assert phases == ["total", "navigate", "type", "click", "read"]
        assert result["unmeasured"][-1]["phase"] == "focus"
    print("losses self-test passed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    if args.self_test:
        return self_test()
    report = inventory(ROOT / "benchmarks/results")
    output = ROOT / ".tools/losses.json"
    output.parent.mkdir(exist_ok=True)
    output.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")
    print(f"{output}: {len(report['inputs'])} files, {len(report['failures'])} failed rows")
    counts = Counter((r["sha256_prefix"], r["against"], "total" if r["phase"] == "total" else "phase")
                     for r in report["losses"])
    for (build, peer, kind), count in counts.items():
        print(f"{build} vs {peer}: {count} {kind} losses")


if __name__ == "__main__":
    main()
