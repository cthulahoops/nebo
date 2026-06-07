#!/usr/bin/env python3
"""Print a human-readable summary of Kobo/Nebo ink.bink data."""

import argparse
import json
import zipfile
from collections import Counter
from pathlib import Path
from typing import Any, Iterable

from nebo.bink import (
    AbsoluteFloatStroke,
    Bink,
    CompressedInt16DeltaStroke,
    parse_bink,
    parse_bink_bytes,
)

DELTA_UNITS_PER_MM = 500.0


def channel_name(raw: bytes) -> str:
    return raw.decode("ascii", errors="replace").strip() or repr(raw)


def points_for_stroke(stroke: Any) -> tuple[tuple[float, float], ...]:
    if isinstance(stroke, CompressedInt16DeltaStroke):
        x = stroke.header.x0
        y = stroke.header.y0
        points: list[tuple[float, float]] = []
        for dx, dy in zip(stroke.dx, stroke.dy):
            x += dx / DELTA_UNITS_PER_MM
            y += dy / DELTA_UNITS_PER_MM
            points.append((x, y))
        return tuple(points)

    if isinstance(stroke, AbsoluteFloatStroke):
        return tuple(zip(stroke.x, stroke.y))

    return ()


def stroke_point_count(stroke: Any) -> int:
    if isinstance(stroke, CompressedInt16DeltaStroke):
        return stroke.point_count
    if isinstance(stroke, AbsoluteFloatStroke):
        return stroke.header.point_count
    return len(points_for_stroke(stroke))


def stroke_timestamp(stroke: Any) -> int | None:
    header = getattr(stroke, "header", None)
    return getattr(header, "timestamp", None)


def stroke_force_values(stroke: Any) -> Iterable[float | int]:
    if isinstance(stroke, CompressedInt16DeltaStroke):
        return stroke.pressure
    if isinstance(stroke, AbsoluteFloatStroke):
        return stroke.force
    return ()


def bounds(
    points: Iterable[tuple[float, float]],
) -> tuple[float, float, float, float] | None:
    pts = list(points)
    if not pts:
        return None
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return (min(xs), min(ys), max(xs), max(ys))


def fmt_bounds(b: tuple[float, float, float, float] | None) -> str:
    if b is None:
        return "n/a"
    return f"x={b[0]:.2f}..{b[2]:.2f} mm, y={b[1]:.2f}..{b[3]:.2f} mm"


def printable_bytes(value: bytes, max_len: int = 80) -> str:
    if not value:
        return ""
    try:
        text = value.decode("utf-8")
        if all(ch.isprintable() or ch in "\r\n\t" for ch in text):
            return repr(text if len(text) <= max_len else text[: max_len - 1] + "…")
    except UnicodeDecodeError:
        pass
    hexed = value.hex(" ")
    return hexed if len(hexed) <= max_len else hexed[: max_len - 1] + "…"


def range_text(ranges: Iterable[Any]) -> str:
    parts = []
    for r in ranges:
        if r.start == r.end:
            parts.append(str(r.start))
        else:
            parts.append(f"{r.start}-{r.end}")
    return ", ".join(parts) or "-"


def build_summary(path: Path | str, bink: Bink, size_bytes: int | None = None) -> dict[str, Any]:
    channel_count = sum(len(block.channels) for block in bink.channel_blocks)
    layout_count = sum(len(block.layouts) for block in bink.channel_blocks)
    all_points = [pt for stroke in bink.strokes for pt in points_for_stroke(stroke)]
    timestamps = [
        ts for ts in (stroke_timestamp(s) for s in bink.strokes) if ts is not None
    ]
    forces = [v for stroke in bink.strokes for v in stroke_force_values(stroke)]

    encoding_counts: dict[str, int] = {}
    for stroke in bink.strokes:
        name = type(stroke).__name__
        encoding_counts[name] = encoding_counts.get(name, 0) + 1

    return {
        "file": str(path),
        "size_bytes": size_bytes if size_bytes is not None else Path(path).stat().st_size,
        "channel_blocks": len(bink.channel_blocks),
        "channels": channel_count,
        "layouts": layout_count,
        "strokes": len(bink.strokes),
        "points": sum(stroke_point_count(s) for s in bink.strokes),
        "encoding_counts": encoding_counts,
        "bounds_mm": bounds(all_points),
        "timestamps": (min(timestamps), max(timestamps)) if timestamps else None,
        "pressure_or_force": (min(forces), max(forces)) if forces else None,
        "footer_records": len(bink.records),
        "footer_ranges": len(bink.ranges),
        "unknowns": [u.hex(" ") if isinstance(u, bytes) else u for u in bink.unknowns],
    }


def jsonable(value: Any) -> Any:
    if isinstance(value, bytes):
        return value.hex(" ")
    if isinstance(value, tuple):
        return [jsonable(v) for v in value]
    if isinstance(value, list):
        return [jsonable(v) for v in value]
    if isinstance(value, dict):
        return {k: jsonable(v) for k, v in value.items()}
    return value


def print_text(path: Path | str, bink: Bink, show_strokes: bool, show_footer: bool, size_bytes: int | None = None) -> None:
    summary = build_summary(path, bink, size_bytes)

    print(f"File: {summary['file']}")
    print(f"Size: {summary['size_bytes']} bytes")
    print(f"Channel blocks: {summary['channel_blocks']}")
    print(f"Channels: {summary['channels']}")
    for block_i, block in enumerate(bink.channel_blocks):
        print(
            f"  Block {block_i}: channels={len(block.channels)} "
            f"layouts={len(block.layouts)} unknown={block.unknown_0}"
        )
        for i, ch in enumerate(block.channels):
            unit = f" {ch.unit}" if ch.unit else ""
            print(
                f"    {i}: {channel_name(ch.name)} "
                f"type={ch.value_type} descriptor={ch.descriptor} unit={unit.strip() or '-'} "
                f"unknowns=({ch.unknown_0}, {ch.unknown_1})"
            )

    print(f"Layout entries: {summary['layouts']}")
    print(f"Strokes: {summary['strokes']}")
    print("Stroke encodings:")
    for name, count in summary["encoding_counts"].items():
        print(f"  {name}: {count}")
    print(f"Points: {summary['points']}")
    print(f"Bounds: {fmt_bounds(summary['bounds_mm'])}")
    if summary["timestamps"]:
        print(f"Timestamps: {summary['timestamps'][0]}..{summary['timestamps'][1]}")
    if summary["pressure_or_force"]:
        print(
            f"Pressure/force: {summary['pressure_or_force'][0]}..{summary['pressure_or_force'][1]}"
        )
    print(f"Footer records: {summary['footer_records']}")
    if bink.records:
        labels = Counter(rec.name for rec in bink.records)
        label_text = ", ".join(
            f"{name}({count})" if count > 1 else name
            for name, count in sorted(labels.items())
        )
        print(f"Footer labels: {label_text}")
    print(f"Footer trailing ranges: {summary['footer_ranges']}")
    print(f"Unknown header/footer fields: {summary['unknowns']}")

    if show_strokes:
        print("\nStrokes:")
        for i, stroke in enumerate(bink.strokes):
            pts = points_for_stroke(stroke)
            print(
                f"  {i}: {type(stroke).__name__} "
                f"points={stroke_point_count(stroke)} "
                f"timestamp={stroke_timestamp(stroke)} "
                f"bounds=({fmt_bounds(bounds(pts))})"
            )

    if show_footer:
        print("\nFooter records:")
        for i, rec in enumerate(bink.records):
            value = printable_bytes(rec.value)
            value_suffix = f" value={value}" if value else ""
            print(
                f"  {i}: name={rec.name!r} ranges={range_text(rec.ranges)} "
                f"prefix={rec.prefix} tag={rec.tag} id={rec.record_id} "
                f"terminator={rec.terminator.hex(' ')}{value_suffix}"
            )


def notebook_page_order(z: zipfile.ZipFile) -> list[str]:
    try:
        rel = json.loads(z.read("rel.json"))
        pages = rel.get("pages", {})
        if isinstance(pages, dict):
            return list(pages.keys())
    except Exception:
        pass

    ids: list[str] = []
    for name in z.namelist():
        parts = name.split("/")
        if len(parts) == 3 and parts[0] == "pages" and parts[2] == "ink.bink":
            ids.append(parts[1])
    return ids


def parse_nebo_pages(path: Path) -> list[tuple[str, int, Bink]]:
    pages: list[tuple[str, int, Bink]] = []
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
        for idx, page_id in enumerate(notebook_page_order(z), start=1):
            ink_name = f"pages/{page_id}/ink.bink"
            if ink_name not in names:
                continue
            data = z.read(ink_name)
            display_name = f"{path}!{ink_name}"
            try:
                pages.append((display_name, len(data), parse_bink_bytes(data)))
            except Exception as exc:
                raise ValueError(f"failed to parse page {idx} {page_id}: {exc}") from exc
    return pages


def is_nebo_file(path: Path) -> bool:
    if path.suffix.lower() == ".nebo":
        return True
    if not zipfile.is_zipfile(path):
        return False
    with zipfile.ZipFile(path) as z:
        return any(
            name.startswith("pages/") and name.endswith("/ink.bink")
            for name in z.namelist()
        )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("filename", type=Path, help="path to an ink.bink or .nebo file")
    parser.add_argument(
        "--strokes",
        action="store_true",
        help="include one-line details for every stroke",
    )
    parser.add_argument(
        "--footer", action="store_true", help="include footer/style records"
    )
    parser.add_argument(
        "--json", action="store_true", help="emit machine-readable JSON summary"
    )
    args = parser.parse_args()

    if is_nebo_file(args.filename):
        try:
            pages = parse_nebo_pages(args.filename)
        except Exception as exc:
            parser.exit(2, f"error: failed to parse {args.filename}: {exc}\n")

        if args.json:
            payload = {
                "file": str(args.filename),
                "pages": [
                    build_summary(display_name, bink, size_bytes)
                    for display_name, size_bytes, bink in pages
                ],
            }
            print(json.dumps(jsonable(payload), indent=2))
        else:
            print(f"Notebook: {args.filename}")
            print(f"Pages with ink.bink: {len(pages)}")
            for idx, (display_name, size_bytes, bink) in enumerate(pages, start=1):
                print(f"\n=== Page {idx}: {display_name} ===")
                print_text(display_name, bink, args.strokes, args.footer, size_bytes)
        return 0

    try:
        bink = parse_bink(args.filename)
    except Exception as exc:
        parser.exit(2, f"error: failed to parse {args.filename}: {exc}\n")

    if args.json:
        print(json.dumps(jsonable(build_summary(args.filename, bink)), indent=2))
    else:
        print_text(args.filename, bink, args.strokes, args.footer)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
