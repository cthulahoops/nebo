# BINK file format

This document describes the `ink.bink` binary format as inferred from `nebo/bink.py` and the test snapshots.

All multi-byte scalar values are little-endian.

## Primitive encodings

| Type | Size | Meaning |
| --- | ---: | --- |
| `u8` | 1 | unsigned byte |
| `u16` | 2 | unsigned 16-bit integer |
| `i16` | 2 | signed 16-bit integer |
| `u32` | 4 | unsigned 32-bit integer |
| `f32` | 4 | IEEE-754 32-bit float |
| `bytes[n]` | `n` | raw bytes |
| `string` | variable | `u32 length` followed by `length` ASCII bytes |
| `array<T>` | variable | `u32 count` followed by `count` items of type `T` |
| `array<T>[n]` | variable | exactly `n` items of type `T` |

## Top-level file layout

```text
BinkFile =
  magic: bytes[4]                         # must be "BINK"
  unknown_0: bytes[6]                     # observed: 00 05 00 00 00 00
  channel_blocks: array<ChannelBlock>
  strokes: array<Stroke>
  unknown_2: u32                          # observed: 0
  footer_records: array<FooterRecord>
  footer_prefix: u8
  unknown_3: u32
  unknown_4: u32                          # observed: 0
  footer_ranges: array<FooterRange>
  optional_separator: u8                  # present only if footer_ranges is non-empty and next byte is 00
  end_marker: bytes[15]                   # fe 00 00 08 followed by 11 zero bytes
```

The parser rejects files when:

- the magic is not `BINK`,
- the 15-byte end marker is not `fe 00 00 08 00 00 00 00 00 00 00 00 00 00 00`, or
- any bytes remain after the end marker.

Observed files usually have one `ChannelBlock`, but pages may contain multiple channel blocks. One observed page has a second, XY-only channel block in addition to the normal X/Y/F/T block. Empty pages still contain the header/channel metadata and footer terminator, but have zero strokes, zero footer records, and zero footer ranges.

## Channel block

```text
ChannelBlock =
  channel_count: u32
  unknown_0: u32                          # observed: 1
  channels: array<Channel>[channel_count]
  layouts: array<LayoutEntry>
  unknown_scale_x: u32                    # observed: 1000
  unknown_scale_y: u32                    # observed: 1000
  unknown_count_or_dim: u32               # observed: 3
  separator_or_flags: u8                  # observed: 0
```

Observed channel blocks commonly describe four sample channels: X, Y, F, and T. A second observed block describes only X and Y.

### Channel

```text
Channel =
  name: bytes[2]
  value_type: u8
  descriptor: u8
  unknown_0: u8
  has_unit: u32
  unit: string                            # only present when has_unit != 0
  unknown_1: u32
```

Observed channels:

| Name | value_type | descriptor | unknown_0 | has_unit | unit | unknown_1 | Meaning |
| --- | ---: | ---: | ---: | ---: | --- | ---: | --- |
| `X` | 4 | 1 | 0 | 1 | `mm` | 1 | x coordinate in millimetres |
| `Y` | 4 | 1 | 0 | 1 | `mm` | 1 | y coordinate in millimetres |
| `Y` | 4 | 1 | 0 | 1 | `mm` | 36 | y coordinate in millimetres, seen in an XY-only second block |
| `F` | 4 | 1 | 0 | 0 | — | 1 | force/pressure-like value |
| `T` | 2 | 1 | 0 | 1 | `ms` | 68 | timestamp in milliseconds |

`name` is stored as two bytes. For one-character names, snapshots show it decoded as the single visible character.

### Layout entry

```text
LayoutEntry =
  offset_or_component_offset: u32
  block_or_sample_offset: u32
  byte_width_or_stride: u32
  name_pad_or_flags: u8
  value_type: u8
  descriptor: u8
  unknown_0: u8
```

Observed layout entries for the common block match the four channels:

| Channel | offset_or_component_offset | block_or_sample_offset | byte_width_or_stride | name_pad_or_flags | value_type | descriptor | unknown_0 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| X | 0 | 0 | 8 | 32 | 4 | 1 | 0 |
| Y | 4 | 0 | 8 | 32 | 4 | 1 | 0 |
| F | 0 | 8 | 4 | 32 | 4 | 1 | 0 |
| T | 0 | 12 | 4 | 32 | 2 | 1 | 0 |

This implies a sample layout of two 32-bit floats for X/Y at offsets 0 and 4, a 32-bit value for F at offset 8, and a 32-bit value for T at offset 12.

The observed XY-only second block uses the same X and Y layout rows, with `unknown_scale_x = 1000`, `unknown_scale_y = 0`, `unknown_count_or_dim = 4294967295`, and `separator_or_flags = 0`.

## Strokes

The stroke array is encoded as `u32 stroke_count` followed by `stroke_count` stroke records.

A stroke starts with a 32-bit marker. The marker determines the stroke encoding:

| Marker | Encoding |
| ---: | --- |
| `0xffffffff` | padding stroke |
| `0x80000000` | compressed int16 delta stroke |
| `0x00000000` | absolute float stroke |

### Padding stroke

```text
PaddingStroke =
  marker: u32                             # must be ffffffff
```

No payload follows.

### Compressed int16 delta stroke

```text
CompressedInt16DeltaStroke =
  header: CompressedInt16DeltaHeader
  point_count: u32
  dx: i16[point_count]
  dy: i16[point_count]
  pressure: u8[point_count]
```

Header:

```text
CompressedInt16DeltaHeader =
  marker: u32                             # must be 0x80000000
  timestamp: u32
  unknown_0: u32
  x0: f32
  y0: f32
  hint: u16
  magic: u32                              # must be 0x00000c49
```

Interpretation:

- `x0` and `y0` are the base coordinates for the stroke.
- `dx` and `dy` contain signed 16-bit coordinate deltas for each point.
- `pressure` contains one unsigned byte per point.
- `timestamp` participates in the page timestamp range reported by tests.
- `point_count` is a `u32`. Earlier observations could also be read as `u16 count + u16 zero`, but there are no other observed `u16` counts in the format; counts and lengths are otherwise consistently `u32`.

Observed files primarily use this encoding, but may mix it with absolute-float strokes and padding strokes in the same page.

### Absolute float stroke

```text
AbsoluteFloatStroke =
  header: AbsoluteFloatHeader
  x: f32[point_count]
  y: f32[point_count]
  force: f32[point_count]
  time: u32[point_count]
```

Header:

```text
AbsoluteFloatHeader =
  marker: u32                             # must be 0x00000000
  timestamp: u32
  unknown_0: u32
  magic: u32                              # must be 0x00000c49
  point_count: u32
```

Interpretation:

- `x` and `y` are absolute coordinates, observed in millimetres.
- `force` is a 32-bit float force/pressure-like value.
- `time` contains one unsigned 32-bit timestamp-like value per point.

## Footer records

After strokes and `unknown_2`, the file contains `array<FooterRecord>`.

```text
FooterRecord =
  prefix: u8
  name: string                            # ASCII
  ranges: array<FooterRange>
  value: string                           # length-prefixed raw bytes; often treated as bytes
  tag: u32
  record_id: u32
  terminator: bytes[3]
```

`value` uses the same `u32 length + bytes` representation as strings, but the parser keeps it as raw bytes rather than decoding it.

Snapshots show non-empty ink pages with many footer records, and empty pages with none.

## Footer ranges

`FooterRange` appears both inside `FooterRecord` and in the top-level footer range array.

```text
FooterRange =
  unknown_0: u32
  start: u32
  marker: u16
  unknown_1: u16
  end: u32
```

At top level, non-empty pages contain one or more footer ranges; observed counts include 1, 2, 3, and 6. Empty pages contain zero.

## Observed summary values

From snapshots:

| Page type | Strokes | Encodings | Points | Footer records | Footer ranges | Size |
| --- | ---: | --- | ---: | ---: | ---: | ---: |
| non-empty page | 27 | 27 compressed | 1764 | 21 | 1 | 11239 bytes |
| non-empty page | 96 | 91 compressed, 5 absolute float | 8304 | 94 | 1 | 56976 bytes |
| larger non-empty page | 371 | 340 compressed, 14 absolute float, 17 padding | 21029 | 842 | 3 | 166959 bytes |
| larger non-empty page | 456 | 430 compressed, 8 absolute float, 18 padding | 20610 | 792 | 6 | 166160 bytes |
| empty page | 0 | none | 0 | 0 | 0 | 213 bytes |

Common observed top-level unknowns:

- `unknown_0`: `00 05 00 00 00 00`
- `unknown_2`: `0`
- `unknown_3`: varies with content (`0` on empty pages; observed non-empty values include `110`, `286`, `493`, `564`, `1142`, `1292`, `1531`, `1992`, `2928`, and `2965`)
- `unknown_4`: `0`
