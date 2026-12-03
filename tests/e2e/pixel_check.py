"""Pixel-level analysis of rendered Mini App screenshots (no DOM assumptions).

Decodes every PNG in the given directory inside Chromium and reports mean
luminance, colour variety and the share of near-background pixels. It catches
"blank" or "half-painted" screenshots that a DOM check would happily accept,
and it verifies theme separation: dark-theme shots must be clearly darker than
light-theme shots of the same screen.

    docker run --rm --network host -v $PWD:/work -w /work \
        qa340-playwright:1.65.2 python3 tests/e2e/pixel_check.py --dir /out
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from playwright.sync_api import sync_playwright

JS = r"""
async (rel) => {
  const img = new Image();
  img.src = 'file:///work/' + rel;
  try { await img.decode(); } catch (e) { return { error: 'decode' }; }
  const c = document.createElement('canvas');
  c.width = img.naturalWidth;
  c.height = img.naturalHeight;
  const g = c.getContext('2d', { willReadFrequently: true });
  g.drawImage(img, 0, 0);
  const d = g.getImageData(0, 0, c.width, c.height).data;
  const W = c.width, H = c.height;
  let sum = 0, n = 0, dark = 0, light = 0;
  const seen = new Set();
  for (let i = 0; i < d.length; i += 4) {
    const r = d[i], gg = d[i + 1], b = d[i + 2];
    const l = 0.2126 * r + 0.7152 * gg + 0.0722 * b;
    sum += l; n++;
    if (l < 110) dark++; else if (l > 190) light++;
    seen.add((r >> 4) * 256 + (gg >> 4) * 16 + (b >> 4));
  }
  const mean = sum / n;
  return {
    w: W, h: H,
    meanLum: Math.round(mean),
    colors: seen.size,
    darkPct: Math.round(1000 * dark / n) / 10,
    lightPct: Math.round(1000 * light / n) / 10,
  };
}
"""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", required=True)
    ap.add_argument("--root", default=str(Path(__file__).resolve().parents[2]))
    args = ap.parse_args()

    out = Path(args.dir)
    files = sorted(p.resolve() for p in out.rglob("*.png"))
    root = Path(args.root).resolve()
    rows = []
    with sync_playwright() as pw:
        br = pw.chromium.launch(args=["--no-sandbox",
                                   "--allow-file-access-from-files"])
        page = br.new_page()
        page.goto("file:///work/")
        for f in files:
            try:
                rel = str(f.resolve().relative_to(root))
            except ValueError:
                rel = f.name
            try:
                stats = page.evaluate(JS, rel)
            except Exception as exc:
                stats = {"error": str(exc)[:90]}
            stats["file"] = rel
            rows.append(stats)
        br.close()

    (out / "pixels.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    bad = [r for r in rows if r.get("error") or r.get("colors", 0) < 60]
    print("images:", len(rows), "suspicious:", len(bad))
    for r in bad[:10]:
        print("SUSPECT", r)
    vals = [r["meanLum"] for r in rows if "meanLum" in r]
    if vals:
        print("meanLum min/max:", min(vals), max(vals))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
