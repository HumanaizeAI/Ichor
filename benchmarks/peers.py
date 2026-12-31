"""Build and measure a single release in a fresh folder, one browser at a time."""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import uuid

ROOT = Path(__file__).resolve().parents[1]
JOBS = [
    ("playwright", 51, []),
    ("browser", 31, ["--live"]),
    ("runtime", 31, []),
    ("obstacle", 11, []),
    ("playwright", 3, ["--trace-phases"]),
    ("profile-dom", 21, []),
    ("profile-cold", 15, []),
    ("profile-runtime", 31, []),
    ("profile-frameworks", 11, []),
]


def checked_run(out, build, executable, jobs):
    with (out.parent / "peers.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        out.mkdir()  # No old timings can survive a failed build or browser.
        subprocess.run(build, check=True)
        digest = hashlib.sha256(executable.read_bytes()).hexdigest()
        for cmd, name in jobs:
            subprocess.run([*cmd, "--json", out / name], check=True)
            if hashlib.sha256(executable.read_bytes()).hexdigest() != digest:
                raise ValueError("The release changed during the comparison")
            record = json.loads((out / name).read_text())
            if "sha256" in record:
                measured = record["sha256"]["Ichor"]
            elif "versions" in record:
                versions = record["versions"]
                measured = versions.get("ichor_sha256") or versions["Ichor"]
            else:
                measured = next(r["binary_sha256"] for r in record["engines"] if r["engine"] == "Ichor")
            if digest[:12] not in measured:
                raise ValueError(f"{name} measured a different executable")


def self_test():
    with tempfile.TemporaryDirectory() as directory:
        base = Path(directory)
        old = base / "old"
        old.write_bytes(b"stale binary")
        try:
            checked_run(base / "failed", ["false"], old, [(["touch", base / "ran"], "x")])
        except subprocess.CalledProcessError as e:
            assert e.cmd == ["false"] and not (base / "ran").exists()
        else:
            raise AssertionError("A failed build must stop the run")
        with (base / "peers.lock").open("a") as other:
            fcntl.flock(other, fcntl.LOCK_EX)
            try:
                checked_run(base / "overlap", ["true"], old, [])
            except BlockingIOError:
                assert not (base / "overlap").exists()
            else:
                raise AssertionError("Concurrent timings must fail")
    print("Peer benchmark guards passed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--static-v8", action="store_true")
    args = parser.parse_args()
    if args.self_test:
        self_test()
    else:
        os.chdir(ROOT)
        output = Path(".tools") / f"measure-{uuid.uuid4().hex}"
        print(output.resolve(), flush=True)
        jobs = []
        for script, runs, flags in JOBS:
            name = "livebrowser" if "--live" in flags else "playwright-trace" if "--trace-phases" in flags else script
            jobs.append((["node", f"benchmarks/{script}.cjs", "--runs", str(runs), *flags], name + ".json"))
        build = ["./scripts/build-live", "--release"]
        if args.static_v8:
            build.append("--static-v8")
        checked_run(output, build, Path(".tools/ichor-live"), jobs)
