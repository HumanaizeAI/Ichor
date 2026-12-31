# Screenshot benchmark

Times `fetch --screenshot` in fresh processes and compares the images. Python standard
library only, with its own PNG decoder, so Pillow is not needed. No network access.

```sh
.tools/blood/blood --frozen build --release --offline -o .tools/bench
python3 benchmarks/render.py --candidate .tools/bench --reference .tools/obscura/obscura \
  --json benchmarks/results/render.json --images .tools/render-images
```

Leave out `--candidate` to check only the reference. Nothing is compared then.

## What is checked

- Three small pages built into `render.py`: `boxes` (no text), `text` and `layout` (flexbox and a table).
- 9 timed pairs after 2 warmup pairs (`--pairs`, `--warmups`). The side that goes first swaps every pair.
- Both sides read the same bytes on stdin. Ichor takes `-`. Obscura rejects `-`, so it gets `file:///dev/stdin`.
- Only Obscura gets `--wait 0`, which removes its settle delay. Ichor has no such delay or flag.
- Every image must be a complete 8-bit RGB or RGBA PNG with valid checksums, 1280x720 and more than one color.
- Errors, timeouts and bad images are counted. Any of them withholds that page's verdict and exits 1.
- Pixel difference is the fraction of pixels where any RGB channel is off by more than 8. Transparency is
  drawn on white first. The report gives the median and maximum over the valid pairs.

The JSON holds the machine, binary hashes, arguments, every sample and each image's hash.

## Limits

- **Speed says nothing about correctness.** A renderer that draws less can be faster. Read the time next to
  the pixel difference and look at the saved images. A large difference does not fail the run.
- **The programs do different work.** Obscura starts a browser layer with a JavaScript engine. Ichor draws static HTML.
- **Obscura is the reference, not the truth.** A difference does not show which side is wrong.
- **Mostly white pages hide errors.** Missing text may change only a few percent of pixels, and a small shift
  can change many. Fonts and antialiasing also count. `boxes` has no text, so it shows geometry alone.
- **Three pages are a smoke test.** They cannot prove the PLAN.md rendering gate, which needs a wider set
  and element measurements. Images, scripts, web fonts and full-page capture are not covered.
- **Time includes process startup, PNG encoding and writing the file.** Peak memory is not measured.
- **Nine pairs only show large differences.** The verdict needs a rank-sum p below 0.01. Run on an idle machine
  and check the load values in the JSON.
- `file:///dev/stdin` needs macOS or Linux.
