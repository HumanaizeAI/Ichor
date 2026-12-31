#!/usr/bin/env python3
"""Time and compare screenshots of small local pages from a candidate and a reference build.

Both read the same HTML on stdin in a fresh process. Every timed sample must exit 0, print
nothing on stderr and write a valid, nonblank PNG of the expected size. Any failure is
counted, withholds that page's verdict and makes the run exit 1. See render.md.
"""
import argparse
import hashlib
import json
import os
import pathlib
import platform
import statistics
import struct
import subprocess
import sys
import tempfile
import threading
import time
import zlib

import run

WIDTH, HEIGHT = 1280, 720  # The reference CLI has no size option.
THRESHOLD = 8  # A pixel differs when any channel is off by more than this, as in PLAN.md.
HEAD = "<!DOCTYPE html><html><head><meta charset=utf-8><title>Fixture</title><style>"
PAGES = {
    "boxes": HEAD + """body{margin:0;background:#fff}div{box-sizing:border-box}
.a{width:400px;height:200px;background:#c33;margin:20px}.b{width:50%;height:120px;background:#36c;border:10px solid #222}
.c{width:300px;height:100px;background:#2a6;margin:30px 0 0 200px;padding:20px}.d{height:60px;background:#fc0}
</style></head><body><div class=a></div><div class=b></div><div class=c><div class=d></div></div></body></html>""",
    "text": HEAD + """body{width:700px;margin:40px;font:16px/24px Arial,sans-serif;color:#222}</style></head><body><h1>Fixture heading</h1>"""
    + "<p>Plain prose with <strong>bold</strong>, <em>soft</em> and <a href='/x'>linked</a> words that wrap across the page. "
      "The same sentence repeats so that line breaking matters as much as the shape of each letter.</p>" * 5
    + "<ul><li>One</li><li>Two</li></ul></body></html>",
    "layout": HEAD + """body{margin:0;font:14px/20px Arial,sans-serif}header{background:#234;color:#fff;padding:16px}
.row{display:flex;gap:16px;padding:16px}.card{flex:1;border:1px solid #999;padding:12px;background:#eef}
table{margin:16px;border-collapse:collapse}td,th{border:1px solid #666;padding:6px}</style></head><body>
<header>Header</header><div class=row>"""
    + "".join(f"<div class=card><h2>Card {i}</h2><p>Some text in card {i}.</p></div>" for i in range(3))
    + "</div><table><tr><th>Key</th><th>Value</th></tr><tr><td>a</td><td>1</td></tr></table></body></html>",
}


def decode(data):
    """Return (width, height, RGB bytes composited on white) for an 8-bit RGB or RGBA PNG."""
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("not a PNG")
    at, header, packed, kind = 8, None, b"", b""
    while kind != b"IEND":
        if at + 12 > len(data):
            raise ValueError("truncated PNG")
        size, kind = struct.unpack_from(">I4s", data, at)
        body, check = data[at + 8:at + 8 + size], data[at + 8 + size:at + 12 + size]
        if zlib.crc32(kind + body).to_bytes(4, "big") != check:
            raise ValueError("bad PNG checksum")
        if kind == b"IHDR":
            header = struct.unpack(">IIBBBBB", body)
        elif kind == b"IDAT":
            packed += body
        at += 12 + size
    if not header or header[2] != 8 or header[3] not in (2, 6) or header[4:] != (0, 0, 0):
        raise ValueError(f"unsupported PNG header {header}")
    width, height, step = header[0], header[1], 3 if header[3] == 2 else 4
    if (width, height) != (WIDTH, HEIGHT):
        raise ValueError(f"image is {width}x{height}, expected {WIDTH}x{HEIGHT}")
    raw, stride = zlib.decompress(packed), width * step
    if len(raw) != height * (stride + 1):
        raise ValueError("wrong PNG data length")
    pixels, above = bytearray(), bytearray(stride)
    for y in range(height):
        start = y * (stride + 1)
        rule, line = raw[start], bytearray(raw[start + 1:start + 1 + stride])
        if rule > 4:
            raise ValueError("bad PNG filter")
        if rule and not (rule == 2 and not any(above)):
            for i in range(stride):
                a, b = line[i - step] if i >= step else 0, above[i]
                if rule == 1:
                    guess = a
                elif rule == 2:
                    guess = b
                elif rule == 3:
                    guess = (a + b) // 2
                else:
                    c = above[i - step] if i >= step else 0
                    pa, pb, pc = abs(b - c), abs(a - c), abs(a + b - 2 * c)
                    guess = a if pa <= pb and pa <= pc else b if pb <= pc else c
                line[i] = (line[i] + guess) & 255
        pixels += line
        above = line
    if step == 4:
        rgb, alpha = bytearray(width * height * 3), pixels[3::4]
        for channel in range(3):
            plane = pixels[channel::4]
            if alpha.count(255) != len(alpha):
                plane = bytes((v * a + 255 * (255 - a) + 127) // 255 for v, a in zip(plane, alpha))
            rgb[channel::3] = plane
        pixels = rgb
    return width, height, bytes(pixels)


def differing(ours, theirs):
    """Fraction of pixels with any channel off by more than THRESHOLD."""
    if ours == theirs:
        return 0.0
    planes = [[abs(a - b) > THRESHOLD for a, b in zip(ours[c::3], theirs[c::3])] for c in range(3)]
    return sum(map(any, zip(*planes))) / len(planes[0])


def capture(command, html, timeout, images):
    """Run one process with an empty home. Only spawn to exit is timed. Images are kept by hash."""
    with tempfile.TemporaryDirectory() as home, tempfile.TemporaryFile() as source, tempfile.TemporaryFile() as err:
        source.write(html)
        source.seek(0)
        output = pathlib.Path(home, "page.png")
        env = {"HOME": home, "TMPDIR": home, "PATH": "/usr/bin:/bin"}
        expired = threading.Event()
        start = time.perf_counter()
        process = subprocess.Popen([output if part is None else part for part in command], stdin=source,
                                   stdout=subprocess.DEVNULL, stderr=err, cwd=home, env=env)
        timer = threading.Timer(timeout, lambda: (expired.set(), process.kill()))
        timer.start()
        _, status, usage = os.wait4(process.pid, 0)
        wall = time.perf_counter() - start
        timer.cancel()
        process.returncode = os.waitstatus_to_exitcode(status)
        sample = {"wall_ms": round(wall * 1000, 3), "cpu_ms": round((usage.ru_utime + usage.ru_stime) * 1000, 3)}
        err.seek(0)
        message = err.read(300).decode(errors="replace").strip()
        if expired.is_set():
            return sample | {"failure": "timeout"}
        if process.returncode or message:
            return sample | {"failure": "error", "detail": f"exit {process.returncode}: {message.partition(chr(10))[0]}"}
        data = output.read_bytes() if output.is_file() else b""
    key = hashlib.sha256(data).hexdigest()
    if key not in images:
        try:
            rgb = decode(data)[2]
            blank = rgb == rgb[:3] * (len(rgb) // 3)
            images[key] = {"png": data, "rgb": rgb, "failure": "blank image" if blank else None}
        except (ValueError, zlib.error, struct.error) as error:
            images[key] = {"png": data, "failure": str(error)}
    sample["png_sha256"] = key
    if images[key]["failure"]:
        sample |= {"failure": "mismatch", "detail": images[key]["failure"]}
    return sample


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate", type=run.executable, help="Ichor build; leave out to check only the reference")
    parser.add_argument("--reference", required=True, type=run.executable, help="Obscura 0.3.0")
    parser.add_argument("--pairs", type=int, default=9, help="timed pairs per page, at least 7")
    parser.add_argument("--warmups", type=int, default=2, help="untimed pairs per page")
    parser.add_argument("--timeout", type=float, default=30)
    parser.add_argument("--json", type=pathlib.Path, help="write the report and raw samples here")
    parser.add_argument("--images", type=pathlib.Path, help="save each distinct PNG in this folder")
    options = parser.parse_args()
    if options.pairs < 7 or options.warmups < 1:
        parser.error("need --pairs >= 7 and --warmups >= 1")

    # None stands for the output path. The reference does not take "-", so it opens stdin as a file.
    common = ["fetch", "--quiet", "--dump", "text", "--screenshot", None]
    commands = {"reference": [options.reference, *common, "--wait", "0", "file:///dev/stdin"]}
    if options.candidate:
        commands = {"candidate": [options.candidate, *common, "--width", str(WIDTH), "--height", str(HEIGHT), "-"]} | commands
    report = {
        "date": time.strftime("%Y-%m-%d", time.gmtime()),
        "host": {"os": f"{platform.system()} {platform.release()}", "arch": platform.machine(), "cpu": run.cpu_name(),
                 "cores": os.cpu_count(), "python": platform.python_version(), "load_before": os.getloadavg()},
        "binaries": {side: run.describe(command[0]) for side, command in commands.items()},
        "args": {side: [part or "PNG" for part in command[1:]] for side, command in commands.items()},
        "pairs": options.pairs, "warmups": options.warmups, "size": [WIDTH, HEIGHT], "threshold": THRESHOLD, "pages": {},
    }

    samples = {(page, side): [] for page in PAGES for side in commands}
    images, warmup_failures = {}, 0
    for turn in range(-options.warmups, options.pairs):
        sides = list(commands) if turn % 2 else list(commands)[::-1]
        for page, html in PAGES.items():
            for side in sides:
                sample = capture(commands[side], html.encode(), options.timeout, images)
                if turn >= 0:
                    samples[page, side].append(sample)
                else:
                    warmup_failures += "failure" in sample
    report["host"]["load_after"] = os.getloadavg()
    report["warmup_failures"] = warmup_failures

    failed, compared = warmup_failures, {}
    print("| Page | Side | Wall ms, median [min-max] | CPU ms | Failed | Distinct PNGs |\n|---|---|---|---|---|---|")
    notes = []
    for page, html in PAGES.items():
        entry = {side: run.summarize(samples[page, side]) for side in commands}
        for side in commands:
            result, bad = entry[side], sum(entry[side]["failures"].values())
            result["distinct_pngs"] = len({s["png_sha256"] for s in samples[page, side] if "png_sha256" in s})
            failed += bad
            wall = result.get("wall_ms")
            cells = f"{wall['median']:.1f} [{wall['min']:.1f}-{wall['max']:.1f}] | {result['cpu_ms']['median']:.1f}" if wall else "- | -"
            print(f"| {page} | {side} | {cells} | {bad} | {result['distinct_pngs']} |")
            notes += sorted({f"{page} {side} failed: {s.get('detail', s['failure'])}" for s in samples[page, side] if "failure" in s})
        if options.candidate:
            fractions = []
            for pair in zip(samples[page, "candidate"], samples[page, "reference"]):
                if any("failure" in s for s in pair):
                    continue
                keys = tuple(s["png_sha256"] for s in pair)
                if keys not in compared:
                    compared[keys] = differing(*(images[key]["rgb"] for key in keys))
                fractions.append(compared[keys])
            entry["pixels_differing"] = {"median": statistics.median(fractions), "max": max(fractions),
                                         "pairs": len(fractions)} if fractions else None
            entry["verdict"] = run.verdict(entry["candidate"], entry["reference"])
            pixels = f"{entry['pixels_differing']['median']:.2%} of pixels differ" if fractions else "pixels not compared"
            notes.append(f"{page}: candidate is {entry['verdict']}, {pixels}")
        report["pages"][page] = {"html_sha256": hashlib.sha256(html.encode()).hexdigest()} | entry
    report["failed"] = failed
    print("\n" + "\n".join(notes) if notes else "")
    if not options.candidate:
        print("Reference only: nothing was compared.")
    print(f"Load: {report['host']['load_before']} -> {report['host']['load_after']}")
    if options.json:
        options.json.write_text(json.dumps(report, indent=1) + "\n")
    if options.images:
        options.images.mkdir(parents=True, exist_ok=True)
        for (page, side), runs in samples.items():
            for key in {s["png_sha256"] for s in runs if "png_sha256" in s}:
                (options.images / f"{page}-{side}-{key[:8]}.png").write_bytes(images[key]["png"])
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
