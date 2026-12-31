#!/usr/bin/env python3
"""Time fresh CLI processes of a candidate and a reference build on loopback pages.

Every sample must exit 0, print nothing on stderr, reproduce the expected bytes and
leave exactly one complete request on the server. Any failure is counted, withholds
that case's verdict and makes the run exit 1.
"""
import argparse
import hashlib
import json
import math
import os
import pathlib
import platform
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SIZES = {"small": 4, "large": 1500}  # Repeated sections per page.
FLAGS = {}  # Extra fetch flags by (side, mode), filled from the command line.


def page(sections):
    """Return (HTML, expected markdown), both written here so neither binary is the oracle."""
    html = "<!DOCTYPE html>\n<html><head><title>Fixture</title></head><body><h1>Fixture</h1>\n"
    markdown = "# Fixture\n"
    for i in range(sections):
        html += (f'<h2>Section {i}</h2>\n<p>A <strong>bold</strong> and <em>soft</em> '
                 f'<a href="/item/{i}">link {i}</a> in plain prose.</p>\n'
                 f"<ul><li>One {i}</li><li>Two {i}</li></ul>\n")
        markdown += (f"\n## Section {i}\n\nA **bold** and *soft* [link {i}](/item/{i}) in plain prose.\n\n"
                     f"- One {i}\n- Two {i}\n")
    return (html + "</body></html>").encode(), markdown.encode()


PAGES = {size: page(sections) for size, sections in SIZES.items()}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        # Logged before replying, so the receipt exists by the time the client can exit.
        receipt = {"path": self.path, "sent": 0}
        self.server.receipts.append(receipt)
        start = time.perf_counter()
        size = self.path.partition("?")[0].strip("/")
        body = PAGES[size][0] if size in PAGES else b""
        self.send_response(200 if body else 404)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        receipt["ms"] = (time.perf_counter() - start) * 1000
        receipt["sent"] = len(body)

    def log_message(self, *args):
        pass


def execute(command, timeout):
    """Run one process with an empty home. Only spawn to exit is timed."""
    with tempfile.TemporaryDirectory() as home, tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        env = {"HOME": home, "TMPDIR": home, "PATH": "/usr/bin:/bin"}
        expired = threading.Event()
        start = time.perf_counter()
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=out, stderr=err, cwd=home, env=env)
        timer = threading.Timer(timeout, lambda: (expired.set(), process.kill()))
        timer.start()
        _, status, usage = os.wait4(process.pid, 0)
        wall = time.perf_counter() - start
        timer.cancel()
        process.returncode = os.waitstatus_to_exitcode(status)
        out.seek(0)
        err.seek(0)
        sample = {"wall_ms": round(wall * 1000, 3), "cpu_ms": round((usage.ru_utime + usage.ru_stime) * 1000, 3)}
        if expired.is_set():
            sample["failure"] = "timeout"
        elif process.returncode or err.read(1):
            sample["failure"] = "error"
        return sample, out.read()


def fetch(server, binary, side, mode, size, token, timeout):
    path = f"/{size}?run={token}"
    server.receipts.clear()
    sample, output = execute([binary, "fetch", "--allow-private-network", "--quiet", "--dump", mode,
                              *FLAGS.get((side, mode), []), f"http://127.0.0.1:{server.server_port}{path}"], timeout)
    html, markdown = PAGES[size]
    deadline = time.monotonic() + 1  # The handler may still be recording its last write.
    while server.receipts and not server.receipts[0]["sent"] and time.monotonic() < deadline:
        time.sleep(0.001)
    if "failure" not in sample:
        if [(r["path"], r["sent"]) for r in server.receipts] != [(path, len(html))]:
            sample["failure"] = "receipt"
        elif output != (html if mode == "original" else markdown):
            sample["failure"] = "mismatch"
        else:
            sample["server_ms"] = round(server.receipts[0]["ms"], 3)
    return sample


def summarize(samples):
    good = [s for s in samples if "failure" not in s]
    failures = {kind: sum(s.get("failure") == kind for s in samples)
                for kind in ("error", "timeout", "mismatch", "receipt")}
    result = {"runs": len(samples), "failures": failures}
    for key in ("wall_ms", "cpu_ms", "server_ms"):
        values = [s[key] for s in good if key in s]
        if values:
            result[key] = {"median": round(statistics.median(values), 3), "min": min(values), "max": max(values)}
    return result | {"samples": samples}


def verdict(ours, theirs):
    if any(ours["failures"].values()) or any(theirs["failures"].values()):
        return "invalid: failed samples"
    a, b = ([s["wall_ms"] for s in side["samples"]] for side in (ours, theirs))
    # Rank-sum test (normal approximation), so one noisy outlier cannot decide the case. 2.58 is two-sided p < 0.01.
    wins = sum((x < y) + (x == y) / 2 for x in a for y in b)
    z = (wins - len(a) * len(b) / 2) / math.sqrt(len(a) * len(b) * (len(a) + len(b) + 1) / 12)
    if abs(z) < 2.58:
        return "no measurable difference"
    ratio = statistics.median(b) / statistics.median(a)
    return f"{ratio:.1f}x faster" if ratio > 1 else f"{1 / ratio:.1f}x slower"


def describe(binary):
    data = pathlib.Path(binary).read_bytes()
    version = subprocess.run([binary, "--version"], capture_output=True, text=True, timeout=30, check=True).stdout.strip()
    return {"version": version, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def cpu_name():
    if sys.platform == "darwin":
        return subprocess.run(["sysctl", "-n", "machdep.cpu.brand_string"], capture_output=True, text=True).stdout.strip()
    try:
        info = pathlib.Path("/proc/cpuinfo").read_text()
    except OSError:
        return "unknown"
    return next((line.partition(":")[2].strip() for line in info.splitlines() if line.startswith("model name")), "unknown")


def executable(value):
    path = pathlib.Path(value).resolve()
    if not path.is_file() or not os.access(path, os.X_OK):
        raise argparse.ArgumentTypeError(f"not an executable: {value}")
    return str(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate", required=True, type=executable)
    parser.add_argument("--reference", required=True, type=executable)
    parser.add_argument("--reference-args", default="--wait 0", metavar="ARGS",
                        help="extra reference flags for markdown (default: %(default)r, as a page without scripts "
                             "has nothing to settle for); use --reference-args= to compare two of our own builds")
    parser.add_argument("--runs", type=int, default=21, help="timed runs per side and case, at least 7")
    parser.add_argument("--warmups", type=int, default=3)
    parser.add_argument("--timeout", type=float, default=30)
    parser.add_argument("--json", type=pathlib.Path, help="write raw samples here")
    options = parser.parse_args()
    if options.runs < 7 or options.warmups < 1:
        parser.error("need --runs >= 7 and --warmups >= 1")

    FLAGS["reference", "markdown"] = options.reference_args.split()
    binaries = {"candidate": options.candidate, "reference": options.reference}
    report = {
        "date": time.strftime("%Y-%m-%d", time.gmtime()),
        "host": {"os": f"{platform.system()} {platform.release()}", "arch": platform.machine(), "cpu": cpu_name(),
                 "cores": os.cpu_count(), "python": platform.python_version(), "load_before": os.getloadavg()},
        "binaries": {side: describe(binary) for side, binary in binaries.items()},
        "runs": options.runs, "warmups": options.warmups, "timeout_s": options.timeout,
        "flags": {f"{side} {mode}": ["fetch", "--allow-private-network", "--quiet", "--dump", mode, *FLAGS.get((side, mode), [])]
                  for side in binaries for mode in ("original", "markdown")},
        "page_bytes": {size: len(html) for size, (html, _) in PAGES.items()},
    }

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.receipts = []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    cases = [("startup", None)] + [(mode, size) for mode in ("original", "markdown") for size in SIZES]
    results = {(case, side): [] for case in cases for side in binaries}
    spawn = []
    for turn in range(-options.warmups, options.runs):
        # Swap which side goes first every round and rotate the cases.
        sides = list(binaries) if turn % 2 else list(binaries)[::-1]
        shift = turn % len(cases)
        control, _ = execute(["/usr/bin/true"], options.timeout)
        if turn >= 0:
            spawn.append(control)
        for case in cases[shift:] + cases[:shift]:
            for side in sides:
                mode, size = case
                if size:
                    sample = fetch(server, binaries[side], side, mode, size, f"{turn}-{side}", options.timeout)
                else:
                    sample, output = execute([binaries[side], "--version"], options.timeout)
                    if "failure" not in sample and output.decode().strip() != report["binaries"][side]["version"]:
                        sample["failure"] = "mismatch"
                if turn >= 0:
                    results[case, side].append(sample)
    server.shutdown()
    report["host"]["load_after"] = os.getloadavg()

    report["spawn_control"] = summarize(spawn)
    report["cases"] = {}
    failed = sum(report["spawn_control"]["failures"].values())
    print(f"{options.runs} runs per side, wall ms as median [min-max], then median CPU ms\n")
    print("| Case | Candidate | CPU | Reference | CPU | Candidate is | Failed |\n|---|---|---|---|---|---|---|")
    for case in cases:
        ours, theirs = (summarize(results[case, side]) for side in binaries)
        name = " ".join(filter(None, case))
        report["cases"][name] = {"verdict": verdict(ours, theirs), "candidate": ours, "reference": theirs}
        bad = sum(ours["failures"].values()) + sum(theirs["failures"].values())
        failed += bad
        cells = []
        for side in (ours, theirs):
            wall = side.get("wall_ms")
            cells += [f"{wall['median']:.1f} [{wall['min']:.1f}-{wall['max']:.1f}]", f"{side['cpu_ms']['median']:.1f}"] if wall else ["-", "-"]
        print(f"| {name} | {' | '.join(cells)} | {report['cases'][name]['verdict']} | {bad} |")
    control = report["spawn_control"].get("wall_ms", {})
    print(f"\nSpawn control (/usr/bin/true): {control}\nLoad: {report['host']['load_before']} -> {report['host']['load_after']}")
    if options.json:
        options.json.write_text(json.dumps(report, indent=1) + "\n")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
