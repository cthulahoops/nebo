# Kobo/Nebo `.nebo` / `ink.bink` format notes

Date: 2026-06-04

These are working notes from reverse-engineering Kobo Advanced Notebook `.nebo` files enough to extract raw pen strokes as SVG. The format is proprietary MyScript/Nebo data, so field names below are inferred.

## Container layout

A `.nebo` file is a ZIP archive. Current Kobo/Nebo notebooks have this shape:

```text
meta.json
rel.json
index.bdom
pages/<page-id>/meta.json
pages/<page-id>/page.bdom
pages/<page-id>/ink.bink
pages/<page-id>/style.css
```

Observed magic values:

```text
index.bdom / page.bdom  => BDOM
ink.bink                => BINK
```

`BDOM` appears to be MyScript's binary DOM. It contains page/object/analyzer structures and readable strings such as `strokes`, `analyzerStroke`, `xmax`, `ymax`, etc. The current extractor does not decode BDOM beyond using page IDs from `rel.json`.

`BINK` contains raw ink/stroke data.

## Page geometry

The top-level `meta.json` contains Kobo page geometry and DPI:

```json
"iink-user-metadata": {
  "kobo": {
    "dpi": { "x": 228, "y": 228 },
    "geometry": { "width": 1404, "height": 1872 },
    "device": "condor"
  }
}
```

The extractor converts this to physical page size in millimetres:

```text
page_width_mm  = width_px  / dpi_x * 25.4
page_height_mm = height_px / dpi_y * 25.4
```

For the test document:

```text
1404 px / 228 dpi * 25.4 = 156.4 mm
1872 px / 228 dpi * 25.4 = 208.5 mm
```

SVG coordinates are emitted in this same millimetre coordinate system.

## BINK channel header

`ink.bink` begins with `BINK` followed by a small channel/schema header. In the current samples this header names four channels:

```text
X  unit mm
Y  unit mm
F  unit (none observed in header)  # force/pressure, inferred
T  unit msD                       # timestamp/time delta, inferred
```

This matches the payloads now seen around each stroke: an `F` pressure/force array after coordinate data and a `T`-like timestamp/time value in the per-stroke preamble.

In `pen test.nebo` and `pens2.nebo`, the header immediately before the first stroke preamble is 177 bytes long. The final uint32 before the first preamble appears to be the stroke count:

```text
pen test.nebo active page vzivulkf: ... 0x18 = 24 strokes
pen test.nebo removed page kkmzjhnm: ... 0x0b = 11 strokes
pens2.nebo active page giyrrxrh:    ... 0x1b = 27 strokes
```

## BINK stroke preamble and record signature

Each decoded stroke is preceded by a 12-byte preamble. Earlier notes treated this as a previous-stroke tail, but the same structure appears before the first stroke and is absent after the final stroke, so it belongs to the following stroke.

Observed preamble layout:

```text
pre+0  uint32 marker_or_flags       # usually 0x80000000
pre+4  uint32 timestamp_or_time     # monotonic across strokes on a page
pre+8  uint32 small_constant        # 23 in pen test; 24 in pens2; 19/0 in some older samples
```

The stroke geometry record starts immediately after this preamble. The current scanner still finds geometry records by their internal signature, but a stricter parser can scan for `00 00 00 80`, read the preamble, then parse the following geometry record.

The currently sampled Kobo/Nebo 4.38-era BINK files contain repeated stroke geometry records with a strong observed signature:

```text
off+10 = 0x49
off+11 = 0x0c
off+12 = 0x00
off+13 = 0x00
off+14 = uint16 point_count
off+16 = 0x00
off+17 = 0x00
```

The current parser scans byte-by-byte for records matching this signature and then validates candidate points against the page bounds.

Two stroke encodings have been observed.

## Encoding A: compressed int16 deltas

This is the common encoding for most strokes.

Inferred layout:

```text
off+0   float32 x0_mm
off+4   float32 y0_mm
off+8   uint16 stroke_scalar_or_width_hint  # nonzero
off+10  0x49
off+11  0x0c
off+12  0x00
off+13  0x00
off+14  uint16 point_count
off+16  0x00
off+17  0x00
off+18  int16 dx[point_count]
        int16 dy[point_count]
```

Points are reconstructed cumulatively from the origin:

```text
cx = x0_mm
cy = y0_mm
for each i:
  cx += dx[i] / 500.0
  cy += dy[i] / 500.0
  point[i] = (cx, cy)
```

### Delta scale

The delta scale appears to be:

```text
500 units per mm
1 unit = 0.002 mm = 2 µm
```

This is not currently known to be stored explicitly in visible JSON metadata. It is inferred from the data and device DPI.

For the test device:

```text
1 screen px = 25.4 / 228 = 0.1114 mm
1 screen px = 0.1114 * 500 = 55.7 BINK delta units
```

The common delta values in BINK are `55`, `56`, `111`, `112`, etc., which correspond almost exactly to one or two screen pixels. Using `1000 units/mm` made strokes half-length; `500 units/mm` matches the reader photo and the absolute-float strokes.

### `off+8` nonzero scalar

For compressed-delta strokes, `off+8:uint16` is consistently nonzero. Examples:

```text
0x0ef0 = 3824
0x100a = 4106
0x1404 = 5124
0x1926 = 6438
```

This does not appear to be the encoding enum itself. It may be a fixed-point stroke scalar such as width/pressure/brush parameter. A plausible interpretation is Q12 fixed point:

```text
3824 / 4096 = 0.93
4106 / 4096 = 1.00
5124 / 4096 = 1.25
6438 / 4096 = 1.57
```

This needs verification with controlled tests using different pen widths/pressure.

### Width-hint rendering experiment

An experiment was run using:

```text
stroke_width = base_width * (uint16(off+8) / 4096)
```

Generated comparisons used:

```text
base_width = 0.35 mm
base_width = 0.625 mm  # Kobo CSS .smartpen -myscript-pen-width
```

Result on `neboformat.nebo`:

- `base_width=0.35` with the hint looked very similar to the fixed-width output.
- `base_width=0.625` was visibly too heavy/worse.
- There was no clear visual improvement from applying the inferred scalar.

Conclusion: `off+8 / 4096` should remain an experimental hypothesis only. It may not be visual stroke width, or it may be only one part of a more complex renderer model. The extractor should keep fixed stroke width as the default for now.

## Encoding B: absolute float32 points

Some strokes use absolute float32 `(x, y)` point pairs rather than int16 deltas. In the controlled test document this encoding recovered:

- the continuously drawn left square
- the second quickly drawn long horizontal line
- a few tiny marks/segments

Inferred layout:

```text
off+0   unknown 4 bytes
off+4   unknown 4 bytes
off+8   uint16 zero                         # observed discriminator
off+10  0x49
off+11  0x0c
off+12  0x00
off+13  0x00
off+14  uint16 point_count
off+16  0x00
off+17  0x00
off+18  repeated float32 x_mm, float32 y_mm pairs
```

Unlike compressed-delta records, `off+0` and `off+4` are not usable as `(x0, y0)`. They may be flags, timestamps, or other per-stroke metadata.

The discriminator currently used by the extractor is:

```text
if uint16(off+8) == 0:
  parse as absolute-float
else:
  parse as compressed int16 deltas
```

This held for the current samples:

```text
neboformat.nebo page 1:
  delta-int16:     91 strokes, off+8 always nonzero
  absolute-float:   5 strokes, off+8 always zero

June 2026.nebo sampled pages:
  delta-int16:     off+8 always nonzero
  absolute-float:  off+8 always zero
```

## Bytes after point arrays: pressure/force and time

For delta strokes, the parser currently stops after:

```text
off + 18 + 4 * point_count
```

The following bytes are now inferred as channel payloads rather than random padding:

```text
uint8 pressure_or_force[point_count]   # F channel, 0..255 maps to 0.0..1.0
```

After that pressure array, the next bytes are usually the **next stroke's 12-byte preamble**, not a tail for the current stroke:

```text
uint32 0x80000000
uint32 timestamp_or_time_value
uint32 small_constant
```

This explains why the final stroke has no such marker after its pressure bytes; instead, the file moves into footer/style metadata.

Some delta records immediately before an absolute-float record only have `point_count + 2` bytes before the next matched geometry signature; the next-stroke preamble is still present, but its last 10 bytes are the unknown `off+0..off+9` bytes of the absolute-float record. The scanner handles this by searching for the next geometry signature.

For absolute-float strokes, the parser currently stops after:

```text
off + 18 + 8 * point_count
```

The following payload is usually:

```text
float32 pressure_or_force[point_count]  # F channel, 0.0..1.0
uint32  time[point_count]               # T channel, increasing point times/deltas
```

Then the next stroke's preamble follows, if there is another stroke.

In `pen test.nebo` the one absolute-float stroke has pressure values from `0.24` to `1.0`, then 88 increasing uint32 time values, then the next stroke preamble.

## Known sample results

Controlled file:

```text
neboformat.nebo
page opwblvme ink.bink: 56,976 bytes
extracted strokes: 96
  delta-int16: 91
  absolute-float: 5
```

Earlier Kobo/Nebo 4.38-era notebook sample:

```text
June 2026.nebo: 9 pages, many strokes; mixed delta-int16 and occasional absolute-float records
```

Older `test.nebo` from an earlier session appeared to use a different BINK variant and was not decoded by this parser.

## Current extractor

Implementation file:

```text
nebo_to_svg.py
```

Important current behaviours:

- reads `.nebo` ZIPs
- gets page order from `rel.json` when possible
- reads page dimensions from top-level `meta.json`
- scans `ink.bink` for the `49 0c 00 00 <count> 00 00` signature
- dispatches based on `uint16(off+8)`:
  - zero: absolute float32 points
  - nonzero: compressed int16 deltas
- emits one SVG per page
- optional `--debug` mode colours strokes, marks start/end, and labels stroke indices

Example:

```bash
python3 nebo_to_svg.py neboformat.nebo -o nebo-format-fixed
python3 nebo_to_svg.py neboformat.nebo -o nebo-format-debug --debug
```

## Footer/style metadata and pen mapping

After the final stroke's pressure/time payload, `ink.bink` continues with a footer containing readable MyScript/Nebo metadata. This footer includes strings such as:

```text
active-pen-input
ballpoint-2-0
INPUT
NON_TEXT_STROKES
DIAGRAM
.STYLE
"font-size: ..."
LAYOUT_STROKES
```

The `active-pen-input` records map stroke index ranges to pen/style IDs. The pen ID format appears to be:

```text
<pen-kind>-<weight-index>-<variant-or-color-index>
```

Examples:

```text
ballpoint-3-0
fountain-2-0
brush-1-0
calligraphic-4-0
highlighter-4-2
```

`neboformat.nebo` only contains one pen-style entry:

```text
active-pen-input => ballpoint-1-0
```

That document appears to use one style for all strokes, so the footer is not one entry per stroke. Style records are emitted when needed, with ranges describing which strokes they apply to.

### `pens2.nebo` style-range test

Controlled file:

```text
pens2.nebo
active page giyrrxrh ink.bink: 11,239 bytes
extracted strokes: 27
  delta-int16: 27
```

Observed/footer-decoded mapping:

```text
strokes  0–4   => ballpoint-2-0       # 5 strokes
strokes  5–7   => ballpoint-4-0       # 3 strokes
strokes  8–13  => brush-1-0           # 6 strokes
stroke   14    => highlighter-4-2     # 1 stroke
strokes  15–17 => ballpoint-1-0       # 3 strokes
strokes  18–21 => ballpoint-2-0       # 4 strokes
strokes  22–25 => ballpoint-3-0       # 4 strokes
stroke   26    => highlighter-4-2     # 1 stroke
```

This matched the observed page content exactly, including repeated use of `ballpoint-2-0` and `highlighter-4-2` in separate non-contiguous ranges.

The binary structure around an `active-pen-input` string appears to include a range count and one or more start/end stroke-index ranges, then the pen ID string, then a repeated copy of the same range payload. Precise field labels are still inferred, but the index ranges are clear from `pens2.nebo`.

### `pen test.nebo` findings

Controlled file:

```text
pen test.nebo
active page vzivulkf ink.bink: 25,556 bytes
extracted strokes: 24
  delta-int16:     23
  absolute-float:   1
```

The intended grid was five pen groups by five weights, but the smallest calligraphy entry was accidentally omitted by the human tester. Therefore 24 decoded strokes is correct for the actual page. The removed page `kkmzjhnm` contains 11 older/removed stroke records and is marked in `rel.json` with `"removed": 1`.

Important result: the selected pen weight is **not** simply `off+8`, and `off+8 / 4096` is very unlikely to be selected visual width. Within each five-stroke group the `off+8` values are not monotonic with selected weight, for example:

```text
group 1: 4656, 3902, 4380, 3864, 3986
group 2: 3877, 3884, 3877, 3880, 4286
group 3: 4000, 4160, 4000, 4323, 3884
group 4: 3870, 3884, 3814, 3985, 4016
group 5: 4016, 4131, 0(abs), 4098, 3817
```

The bytes after the coordinate arrays encode per-point pressure/force (`F` channel), not the selected static pen weight. For delta strokes these are one byte per point; for absolute-float strokes these are float32 values. Zero pressure arrays are common for some pen types/weights, suggesting those strokes are rendered with fixed pressure or with style data from elsewhere.

Current best hypothesis: visual stroke width is computed from the footer's pen/style ID (`ballpoint-3-0`, `brush-1-0`, etc.) plus per-point `F` pressure where applicable. BINK contains enough footer metadata to map strokes to selected pen kind/weight.

## Open questions

1. Is `0x49 0x0c` a true geometry record type marker? It is stable in the currently sampled Kobo/Nebo 4.38-era files.
2. What exactly is `off+8` for delta strokes? It is not selected pen weight; it may be an encoding scalar or stroke-level force/normalisation parameter.
3. What are the exact binary field labels in footer `active-pen-input` records? The stroke ranges and pen IDs are clear, but surrounding field meanings need decoding.
4. What are the actual visual width values for each pen ID, e.g. `ballpoint-0-0` through `ballpoint-4-0`?
5. What determines whether a stroke is delta-int16 or absolute-float?
   - Fast/continuous strokes sometimes appear as absolute-float, but not exclusively.
6. Can `page.bdom` provide authoritative stroke bounding boxes, style/pen references, or selected weight values?
7. How do older BINK variants differ?
