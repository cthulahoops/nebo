#!/usr/bin/env python3
"""Experimental Kobo/Nebo .nebo BINK-to-SVG extractor.

This reverse-engineers the compressed stroke layout seen in Kobo Advanced
Notebook .nebo files. It extracts ink.bink strokes as SVG paths. The format is
proprietary, so this is heuristic, but works on the newer BINK files sampled
from this device.
"""
from __future__ import annotations

import argparse
import html
import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

from nebo import NeboDocument
from nebo.bink import AbsoluteFloatStroke, CompressedInt16DeltaStroke, PaddingStroke

MM_PER_INCH = 25.4
# Observed Kobo BINK deltas are in 1/500 mm units on current notebooks.
# Older experiments used 1000, which made strokes about half-length.
DEFAULT_DELTA_UNITS_PER_MM = 500.0


def page_size_mm(doc_meta: dict) -> tuple[float, float]:
    kobo = doc_meta.get("iink-user-metadata", {}).get("kobo", {})
    geom = kobo.get("geometry", {})
    dpi = kobo.get("dpi", {})
    w_px = float(geom.get("width", 1347))
    h_px = float(geom.get("height", 1703))
    dpi_x = float(dpi.get("x", 228))
    dpi_y = float(dpi.get("y", 228))
    return w_px / dpi_x * MM_PER_INCH, h_px / dpi_y * MM_PER_INCH


def points_for_stroke(stroke: Any, delta_units_per_mm: float = DEFAULT_DELTA_UNITS_PER_MM) -> list[tuple[float, float]]:
    if isinstance(stroke, CompressedInt16DeltaStroke):
        x = stroke.header.x0
        y = stroke.header.y0
        points = []
        for dx, dy in zip(stroke.dx, stroke.dy):
            x += dx / delta_units_per_mm
            y += dy / delta_units_per_mm
            points.append((x, y))
        return points

    if isinstance(stroke, AbsoluteFloatStroke):
        return list(zip(stroke.x, stroke.y))

    raise TypeError(f"unknown stroke type: {type(stroke).__name__}")


def stroke_to_svg_data(stroke: Any, delta_units_per_mm: float = DEFAULT_DELTA_UNITS_PER_MM, pen: str | None = None) -> dict:
    if isinstance(stroke, CompressedInt16DeltaStroke):
        return {
            "points": points_for_stroke(stroke, delta_units_per_mm),
            # Normalize so 1.0 is neutral pressure (raw byte 128).
            "pressure": [p / 128.0 for p in stroke.pressure],
            "encoding": "delta-int16",
            "width_hint": stroke.header.hint / 4096.0,
            "pen": pen,
        }

    if isinstance(stroke, AbsoluteFloatStroke):
        return {
            "points": points_for_stroke(stroke, delta_units_per_mm),
            # Float force appears to use 0..1 with 0.5 neutral.
            "pressure": [f * 2.0 for f in stroke.force],
            "encoding": "absolute-float",
            "width_hint": None,
            "pen": pen,
        }

    if isinstance(stroke, PaddingStroke):
        return {"points": [], "pressure": [], "encoding": "padding", "width_hint": None, "pen": pen}

    raise TypeError(f"unknown stroke type: {type(stroke).__name__}")


def pen_ranges_from_footer(bink: Any) -> dict[int, str]:
    """Infer stroke-index -> pen-id from active-pen-input footer records.

    Observed BINK footers store an ``active-pen-input`` record followed by a
    record whose name is the pen id (for example ``ballpoint-2-0``). Both
    records carry the same inclusive stroke ranges.
    """
    by_stroke: dict[int, str] = {}
    records = getattr(bink, "records", ())
    for i, record in enumerate(records[:-1]):
        if getattr(record, "name", None) != "active-pen-input":
            continue
        pen = records[i + 1].name
        if pen in {"active-pen-input", "INPUT", "NON_TEXT_STROKES", "DIAGRAM", ".STYLE", "LAYOUT_STROKES"}:
            continue
        for r in record.ranges:
            for stroke_idx in range(r.start, r.end + 1):
                by_stroke[stroke_idx] = pen
    return by_stroke


# Pen ids look like "{kind}-{size}-{color}", e.g. "ballpoint-2-0".
#
# Size 1..5 maps onto Nebo's named pen widths 0.25/0.35/0.5/0.7/1.0; the
# stroked width on the device is that value times 0.625/0.35 (the page
# style.css notes that -myscript-pen-width:0.625 is "Default pen-width named
# '0.35'"). These match widths measured off a Kobo render of
# tests/fixtures/pens.nebo to within rendering antialias.
SIZE_WIDTH_MM = {1: 0.446, 2: 0.625, 3: 0.893, 4: 1.25, 5: 1.786}

# Kind multipliers calibrated against the same Kobo render: highlighter-4
# measures ~6.6mm (5.3x), and the brush taper fits base 2.8x scaled by
# per-point pressure (raw 61..163 around a 128 neutral).
KIND_WIDTH_FACTOR = {"highlighter": 5.3, "brush": 2.8}

# Color index from the pen id. Kobo renders highlighter color 2 as #878787
# gray; other indices are unknown so far and fall back to black.
PEN_COLORS = {0: "#000000", 2: "#878787"}

DEBUG_COLORS = ["#111111", "#d62728", "#1f77b4", "#2ca02c", "#ff7f0e", "#9467bd", "#8c564b", "#e377c2", "#7f7f7f", "#17becf"]


def pen_style(pen: str | None) -> dict[str, Any]:
    parts = (pen or "").split("-")
    kind = parts[0] if parts else ""
    try:
        size = int(parts[1])
    except (IndexError, ValueError):
        size = 2
    try:
        color_index = int(parts[2])
    except (IndexError, ValueError):
        color_index = 0
    width = SIZE_WIDTH_MM.get(size, SIZE_WIDTH_MM[2]) * KIND_WIDTH_FACTOR.get(kind, 1.0)
    return {
        "kind": kind,
        "color": PEN_COLORS.get(color_index, "#000000"),
        "width": width,
        "pressure_width": kind == "brush",
    }


def path_d(points: list[tuple[float, float]]) -> str:
    if not points:
        return ""
    parts = [f"M {points[0][0]:.3f} {points[0][1]:.3f}"]
    for x, y in points[1:]:
        parts.append(f"L {x:.3f} {y:.3f}")
    return " ".join(parts)


def pressure_paths(points: list[tuple[float, float]], pressure: list[float], width: float, color: str, title: str) -> list[str]:
    """Render a pressure-width stroke as runs of segments sharing a width.

    Round linecaps make consecutive runs overlap smoothly, approximating the
    device's continuously tapered brush strokes.
    """
    paths = []
    run: list[tuple[float, float]] = [points[0]]
    run_width = None
    for (a, b, pa, pb) in zip(points, points[1:], pressure, pressure[1:]):
        seg_width = round(width * max((pa + pb) / 2.0, 0.1), 2)
        if run_width is not None and seg_width != run_width:
            paths.append(f'  <path d="{html.escape(path_d(run))}" stroke="{color}" stroke-width="{run_width:.2f}"><title>{title}</title></path>')
            run = [a]
        run_width = seg_width
        run.append(b)
    if len(run) > 1:
        paths.append(f'  <path d="{html.escape(path_d(run))}" stroke="{color}" stroke-width="{run_width:.2f}"><title>{title}</title></path>')
    return paths


def svg_for_page(strokes: list[dict], page_w: float, page_h: float, title: str, debug: bool = False, width_scale: float = 1.0) -> str:
    styles = {s.get("pen"): pen_style(s.get("pen")) for s in strokes}
    # Paint highlighter strokes first so ink sits on top, as on the device.
    order = sorted(range(len(strokes)),
                   key=lambda i: (styles[strokes[i].get("pen")]["kind"] != "highlighter", i))
    paths = []
    for i in order:
        s = strokes[i]
        pts = s["points"]
        if not pts:
            continue
        pen = s.get("pen") or "unknown"
        style = styles[s.get("pen")]
        width = style["width"] * width_scale
        color = DEBUG_COLORS[i % len(DEBUG_COLORS)] if debug else style["color"]
        pen_title = html.escape(f'stroke {i} {s.get("encoding")} pen {pen}')
        pressure = s.get("pressure") or []
        if style["pressure_width"] and len(pts) > 1 and len(pressure) == len(pts) and any(p > 0 for p in pressure):
            paths.extend(pressure_paths(pts, pressure, width, color, pen_title))
        else:
            d = path_d(pts)
            paths.append(f'  <path d="{html.escape(d)}" stroke="{color}" stroke-width="{width:.3f}"><title>{pen_title}</title></path>')
        if debug:
            paths.append(f'  <circle cx="{pts[0][0]:.3f}" cy="{pts[0][1]:.3f}" r="0.55" fill="#00aa00" stroke="none"><title>{pen_title} start</title></circle>')
            paths.append(f'  <circle cx="{pts[-1][0]:.3f}" cy="{pts[-1][1]:.3f}" r="0.55" fill="#cc0000" stroke="none"><title>stroke {i} end</title></circle>')
            paths.append(f'  <text x="{pts[0][0] + 1:.3f}" y="{pts[0][1] - 1:.3f}" font-size="2.5" fill="{color}" stroke="none">{i}</text>')

    legend = []
    if debug:
        legend_y = 5.0
        for pen, style in styles.items():
            legend.append(f'  <path d="M 3 {legend_y:.3f} L 13 {legend_y:.3f}" stroke="{style["color"]}" stroke-width="{style["width"]:.3f}" fill="none" stroke-linecap="round"/>')
            legend.append(f'  <text x="15" y="{legend_y + 0.9:.3f}" font-size="3" fill="#444444" stroke="none">{html.escape(pen or "unknown")}</text>')
            legend_y += 4.0

    return f'''<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" width="{page_w:.3f}mm" height="{page_h:.3f}mm" viewBox="0 0 {page_w:.3f} {page_h:.3f}">
  <title>{html.escape(title)}</title>
  <rect x="0" y="0" width="{page_w:.3f}" height="{page_h:.3f}" fill="white"/>
  <g fill="none" stroke-linecap="round" stroke-linejoin="round">
{chr(10).join(paths)}
  </g>
  <g id="pen-legend">
{chr(10).join(legend)}
  </g>
</svg>
'''


def find_rasterizer() -> str | None:
    for tool in ("rsvg-convert", "inkscape", "convert"):
        if shutil.which(tool):
            return tool
    return None


def render_png(svg_path: Path, dpi: int = 150) -> Path:
    tool = find_rasterizer()
    if tool is None:
        raise RuntimeError("no SVG rasterizer found (tried rsvg-convert, inkscape, convert)")
    png_path = svg_path.with_suffix(".png")
    if tool == "rsvg-convert":
        cmd = ["rsvg-convert", "-d", str(dpi), "-p", str(dpi), "-o", str(png_path), str(svg_path)]
    elif tool == "inkscape":
        cmd = ["inkscape", str(svg_path), f"--export-dpi={dpi}", f"--export-filename={png_path}"]
    else:
        cmd = ["convert", "-density", str(dpi), str(svg_path), str(png_path)]
    subprocess.run(cmd, check=True)
    return png_path


def extract_nebo(path: Path, out_dir: Path, delta_units_per_mm: float = DEFAULT_DELTA_UNITS_PER_MM, debug: bool = False, width_scale: float = 1.0, pages: list[int] | None = None, png: bool = False, png_dpi: int = 150) -> dict:
    result = {"file": str(path), "pages": []}
    note_dir = out_dir / path.stem
    note_dir.mkdir(parents=True, exist_ok=True)

    with NeboDocument.open(path) as doc:
        doc_meta = doc.metadata
        page_w, page_h = page_size_mm(doc_meta)
        (note_dir / "meta.json").write_text(json.dumps(doc_meta, indent=2), encoding="utf-8")

        for idx, page in enumerate(doc.pages, start=1):
            if pages and idx not in pages:
                continue
            if not page.has_ink:
                continue
            bink = page.parse_ink()
            pen_by_stroke = pen_ranges_from_footer(bink)
            strokes = [
                stroke_to_svg_data(stroke, delta_units_per_mm, pen_by_stroke.get(stroke_idx))
                for stroke_idx, stroke in enumerate(bink.strokes)
            ]
            svg = svg_for_page(strokes, page_w, page_h, f"{path.name} page {idx} {page.id}", debug=debug, width_scale=width_scale)
            svg_name = f"page-{idx:03d}-{page.id}.svg"
            (note_dir / svg_name).write_text(svg, encoding="utf-8")
            if png:
                render_png(note_dir / svg_name, png_dpi)
            page_info = {
                "page": idx,
                "page_id": page.id,
                "ink_bytes": page.ink_size_bytes,
                "strokes": len(strokes),
                "svg": svg_name,
                "delta_units_per_mm": delta_units_per_mm,
                "encodings": {enc: sum(1 for s in strokes if s.get("encoding") == enc)
                              for enc in sorted({s.get("encoding", "unknown") for s in strokes})},
                "pens": {pen: sum(1 for s in strokes if (s.get("pen") or "unknown") == pen)
                         for pen in sorted({s.get("pen") or "unknown" for s in strokes})},
                "width_scale": width_scale,
            }
            result["pages"].append(page_info)

    (note_dir / "extract.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    return result


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("inputs", nargs="+", help=".nebo files or directories containing .nebo files")
    ap.add_argument("-o", "--out", default="nebo-svg", help="output directory")
    ap.add_argument("--delta-units-per-mm", type=float, default=DEFAULT_DELTA_UNITS_PER_MM,
                    help="BINK delta units per mm; current Kobo files appear to use 500")
    ap.add_argument("--debug", action="store_true", help="color strokes and mark start/end points")
    ap.add_argument("--width-scale", type=float, default=1.0,
                    help="multiply all calibrated pen widths by this factor")
    ap.add_argument("--page", type=int, action="append", dest="pages",
                    help="only extract this 1-based page number (repeatable; default all)")
    ap.add_argument("--png", action="store_true", help="also render each SVG to a PNG next to it")
    ap.add_argument("--png-dpi", type=int, default=150, help="DPI for --png rendering")
    args = ap.parse_args()

    inputs = []
    for s in args.inputs:
        p = Path(s)
        if p.is_dir():
            inputs.extend(sorted(p.glob("*.nebo")))
        else:
            inputs.append(p)

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    summary = []
    for p in inputs:
        try:
            r = extract_nebo(p, out_dir, args.delta_units_per_mm, args.debug, args.width_scale,
                             pages=args.pages, png=args.png, png_dpi=args.png_dpi)
            summary.append(r)
            pages = len(r["pages"])
            strokes = sum(pg["strokes"] for pg in r["pages"])
            print(f"{p}: {pages} pages, {strokes} strokes")
        except Exception as e:
            print(f"ERROR {p}: {e}")
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
