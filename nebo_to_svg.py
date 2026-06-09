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
            "encoding": "delta-int16",
            "width_hint": stroke.header.hint / 4096.0,
            "pen": pen,
        }

    if isinstance(stroke, AbsoluteFloatStroke):
        return {
            "points": points_for_stroke(stroke, delta_units_per_mm),
            "encoding": "absolute-float",
            "width_hint": None,
            "pen": pen,
        }

    if isinstance(stroke, PaddingStroke):
        return {"points": [], "encoding": "padding", "width_hint": None, "pen": pen}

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


def pen_styles(strokes: list[dict], base_width: float) -> dict[str, dict[str, Any]]:
    colors = ["#111111", "#d62728", "#1f77b4", "#2ca02c", "#ff7f0e", "#9467bd", "#8c564b", "#e377c2", "#7f7f7f", "#17becf"]
    styles: dict[str, dict[str, Any]] = {}
    for s in strokes:
        pen = s.get("pen") or "unknown"
        if pen in styles:
            continue
        parts = pen.split("-")
        kind = parts[0]
        try:
            weight = int(parts[1])
        except (IndexError, ValueError):
            weight = len(styles) % 5
        width = base_width * (0.65 + 0.35 * weight)
        if kind == "brush":
            width *= 1.35
        elif kind == "highlighter":
            width *= 2.5
        # Nudge by discovery order so even different pen IDs with similar
        # inferred weights are visibly distinct in this exploratory renderer.
        width *= 1.0 + (0.07 * len(styles))
        styles[pen] = {
            "color": colors[len(styles) % len(colors)],
            "width": max(width, 0.08),
        }
    return styles


def path_d(points: list[tuple[float, float]]) -> str:
    if not points:
        return ""
    parts = [f"M {points[0][0]:.3f} {points[0][1]:.3f}"]
    for x, y in points[1:]:
        parts.append(f"L {x:.3f} {y:.3f}")
    return " ".join(parts)


def svg_for_page(strokes: list[dict], page_w: float, page_h: float, title: str, debug: bool = False, use_width_hint: bool = False, base_width: float = 0.35) -> str:
    paths = []
    styles = pen_styles(strokes, base_width)
    for i, s in enumerate(strokes):
        d = path_d(s["points"])
        if not d:
            continue
        pen = s.get("pen") or "unknown"
        style = styles[pen]
        width = style["width"]
        if use_width_hint and s.get("width_hint"):
            width *= float(s["width_hint"])
        color = style["color"]
        width_attr = f' stroke-width="{width:.3f}"'
        pen_title = html.escape(f'stroke {i} {s.get("encoding")} pen {pen}')
        if debug:
            pts = s["points"]
            paths.append(f'  <path d="{html.escape(d)}" stroke="{color}"{width_attr}><title>{pen_title}</title></path>')
            paths.append(f'  <circle cx="{pts[0][0]:.3f}" cy="{pts[0][1]:.3f}" r="0.55" fill="#00aa00" stroke="none"><title>{pen_title} start</title></circle>')
            paths.append(f'  <circle cx="{pts[-1][0]:.3f}" cy="{pts[-1][1]:.3f}" r="0.55" fill="#cc0000" stroke="none"><title>stroke {i} end</title></circle>')
            paths.append(f'  <text x="{pts[0][0] + 1:.3f}" y="{pts[0][1] - 1:.3f}" font-size="2.5" fill="{color}" stroke="none">{i}</text>')
        else:
            paths.append(f'  <path d="{html.escape(d)}" stroke="{color}"{width_attr}><title>{pen_title}</title></path>')

    legend = []
    legend_y = 5.0
    for pen, style in styles.items():
        legend.append(f'  <path d="M 3 {legend_y:.3f} L 13 {legend_y:.3f}" stroke="{style["color"]}" stroke-width="{style["width"]:.3f}" fill="none" stroke-linecap="round"/>')
        legend.append(f'  <text x="15" y="{legend_y + 0.9:.3f}" font-size="3" fill="{style["color"]}" stroke="none">{html.escape(pen)}</text>')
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


def extract_nebo(path: Path, out_dir: Path, delta_units_per_mm: float = DEFAULT_DELTA_UNITS_PER_MM, debug: bool = False, use_width_hint: bool = False, base_width: float = 0.35) -> dict:
    result = {"file": str(path), "pages": []}
    note_dir = out_dir / path.stem
    note_dir.mkdir(parents=True, exist_ok=True)

    with NeboDocument.open(path) as doc:
        doc_meta = doc.metadata
        page_w, page_h = page_size_mm(doc_meta)
        (note_dir / "meta.json").write_text(json.dumps(doc_meta, indent=2), encoding="utf-8")

        for idx, page in enumerate(doc.pages, start=1):
            if not page.has_ink:
                continue
            bink = page.parse_ink()
            pen_by_stroke = pen_ranges_from_footer(bink)
            strokes = [
                stroke_to_svg_data(stroke, delta_units_per_mm, pen_by_stroke.get(stroke_idx))
                for stroke_idx, stroke in enumerate(bink.strokes)
            ]
            svg = svg_for_page(strokes, page_w, page_h, f"{path.name} page {idx} {page.id}", debug=debug, use_width_hint=use_width_hint, base_width=base_width)
            svg_name = f"page-{idx:03d}-{page.id}.svg"
            (note_dir / svg_name).write_text(svg, encoding="utf-8")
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
                "use_width_hint": use_width_hint,
                "base_width": base_width,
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
    ap.add_argument("--use-width-hint", action="store_true",
                    help="scale path stroke-width by the inferred off+8 Q12 width/pressure hint")
    ap.add_argument("--base-width", type=float, default=0.35, help="base SVG stroke width in mm")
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
            r = extract_nebo(p, out_dir, args.delta_units_per_mm, args.debug, args.use_width_hint, args.base_width)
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
