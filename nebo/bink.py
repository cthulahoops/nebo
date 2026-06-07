from dataclasses import dataclass
import os
import struct


class BinaryStruct:
    STRUCT: struct.Struct

    @classmethod
    def read(cls, reader):
        return cls(*reader.unpack(cls.STRUCT))


@dataclass(frozen=True, slots=True)
class Bink:
    channel_blocks: tuple["ChannelBlock", ...]
    strokes: tuple["Stroke", ...]
    records: tuple["FooterRecord", ...]
    ranges: tuple["FooterRange", ...]
    unknowns: tuple[int, ...]

    @classmethod
    def read(cls, stream):
        (magic,) = stream.unpack(struct.Struct("<4s"))
        if magic != b"BINK":
            raise ValueError(magic)

        # The last uint32 in the 10-byte preamble is the number of channel /
        # layout schema blocks. Most files have one block (X/Y/F/T). Some have
        # an additional reduced block (for example X/Y only) before strokes.
        unknown_0, channel_block_count = stream.unpack(struct.Struct("<6sI"))

        channel_blocks = stream.read_many(ChannelBlock, channel_block_count)

        (stroke_count,) = stream.unpack(struct.Struct("<I"))
        strokes = tuple(Stroke.read(stream) for _ in range(stroke_count))

        (unknown_2,) = stream.unpack(struct.Struct("<I"))

        records = stream.read_many(FooterRecord)

        (prefix, unknown_3, unknown_4) = stream.unpack(struct.Struct("<BII"))
        ranges = stream.read_many(FooterRange)

        separator = None
        if ranges and stream.peek(1) == b"\x00":
            (separator,) = stream.unpack(struct.Struct("<B"))

        end_marker = bytes(stream.read(15))
        if end_marker != b"\xfe\x00\x00\x08" + (b"\x00" * 11):
            raise ValueError(end_marker.hex(" "))

        if stream.tell() != len(stream.data):
            raise ValueError(
                f"unparsed bytes after BINK footer: {len(stream.data) - stream.tell()}"
            )

        return cls(
            channel_blocks,
            strokes,
            records,
            ranges,
            [unknown_0, unknown_2, unknown_3, unknown_4],
        )


@dataclass(frozen=True, slots=True)
class ChannelBlock:
    channels: tuple["Channel", ...]
    layouts: tuple["LayoutEntry", ...]
    unknown_0: int
    unknown_scale_x: int
    unknown_scale_y: int
    unknown_count_or_dim: int
    separator_or_flags: int

    @classmethod
    def read(cls, stream):
        channel_count, unknown_0 = stream.unpack(struct.Struct("<II"))
        channels = stream.read_many(Channel, channel_count)
        layouts = stream.read_many(LayoutEntry)
        (
            unknown_scale_x,
            unknown_scale_y,
            unknown_count_or_dim,
            separator_or_flags,
        ) = stream.unpack(struct.Struct("<IIIB"))

        return cls(
            channels,
            layouts,
            unknown_0,
            unknown_scale_x,
            unknown_scale_y,
            unknown_count_or_dim,
            separator_or_flags,
        )


@dataclass(frozen=True, slots=True)
class Channel:
    PREFIX = struct.Struct("<2sBBB")

    name: bytes
    value_type: int
    descriptor: int
    unknown_0: int
    has_unit: bool
    unit: str | None
    unknown_1: int

    @classmethod
    def read(cls, stream):
        prefix = stream.unpack(cls.PREFIX)

        (has_unit,) = stream.unpack(struct.Struct("<I"))

        unit = None
        if has_unit:
            unit = stream.read_bytes().decode("ascii")

        (unknown_1,) = stream.unpack(struct.Struct("<I"))

        return cls(*prefix, has_unit, unit, unknown_1)


@dataclass(frozen=True, slots=True)
class FooterRange(BinaryStruct):
    STRUCT = struct.Struct("<IIHHI")

    unknown_0: int
    start: int
    marker: int
    unknown_1: int
    end: int


@dataclass(frozen=True, slots=True)
class FooterRecord:
    prefix: int
    name: str
    ranges: tuple[FooterRange, ...]
    value: bytes
    tag: int
    record_id: int
    terminator: bytes

    @classmethod
    def read(cls, stream):
        (prefix,) = stream.unpack(struct.Struct("<B"))
        name = stream.read_bytes().decode("ascii")

        ranges = stream.read_many(FooterRange)

        value = stream.read_bytes()

        (tag, record_id) = stream.unpack(struct.Struct("<II"))
        terminator = bytes(stream.read(3))
        return cls(prefix, name, ranges, value, tag, record_id, terminator)


@dataclass(frozen=True, slots=True)
class LayoutEntry(BinaryStruct):
    STRUCT = struct.Struct("<III4B")

    offset_or_component_offset: int
    block_or_sample_offset: int
    byte_width_or_stride: int
    name_pad_or_flags: int
    value_type: int
    descriptor: int
    unknown_0: int


@dataclass(frozen=True, slots=True)
class CompressedInt16DeltaHeader(BinaryStruct):
    STRUCT = struct.Struct("<IIIffHI")

    marker: int
    timestamp: int
    unknown_0: int
    x0: float
    y0: float
    hint: int
    magic: int


@dataclass(frozen=True, slots=True)
class AbsoluteFloatHeader(BinaryStruct):
    STRUCT = struct.Struct("<IIIIHH")

    marker: int
    timestamp: int
    unknown_0: int
    magic: int
    point_count: int
    unknown_1: int


@dataclass(frozen=True, slots=True)
class CompressedInt16DeltaStroke:
    header: CompressedInt16DeltaHeader
    point_count: int
    unknown_1: int
    dx: tuple[int, ...]
    dy: tuple[int, ...]
    pressure: tuple[int, ...]

    @classmethod
    def read(cls, stream):
        header = CompressedInt16DeltaHeader.read(stream)
        assert header.marker == 0x80000000, hex(header.marker)
        assert header.magic == 0x00000C49, hex(header.magic)

        (point_count, unknown_1) = stream.unpack(struct.Struct("<HH"))

        dx = stream.unpack(struct.Struct(f"<{point_count}h"))
        dy = stream.unpack(struct.Struct(f"<{point_count}h"))
        pressure = tuple(stream.read(point_count))

        return cls(header, point_count, unknown_1, dx, dy, pressure)


@dataclass(frozen=True, slots=True)
class PaddingStroke:
    marker: int = 0xFFFFFFFF

    @classmethod
    def read(cls, stream):
        (marker,) = stream.unpack(struct.Struct("<I"))
        assert marker == 0xFFFFFFFF, hex(marker)
        return cls(marker)


@dataclass(frozen=True, slots=True)
class AbsoluteFloatStroke:
    header: AbsoluteFloatHeader
    x: tuple[float, ...]
    y: tuple[float, ...]
    force: tuple[float, ...]
    time: tuple[int, ...]

    @classmethod
    def read(cls, stream):
        header = AbsoluteFloatHeader.read(stream)
        assert header.marker == 0, hex(header.marker)
        assert header.magic == 0x00000C49, hex(header.magic)

        n = header.point_count
        x = stream.unpack(struct.Struct(f"<{n}f"))
        y = stream.unpack(struct.Struct(f"<{n}f"))
        force = stream.unpack(struct.Struct(f"<{n}f"))
        time = stream.unpack(struct.Struct(f"<{n}I"))

        return cls(header, x, y, force, time)


class Stroke:
    @classmethod
    def read(cls, stream):
        marker = struct.unpack_from("<I", stream.data, stream.tell())[0]
        if marker == 0xFFFFFFFF:
            return PaddingStroke.read(stream)

        if marker == 0x80000000:
            return CompressedInt16DeltaStroke.read(stream)

        magic = struct.unpack_from("<I", stream.data, stream.tell() + 12)[0]
        if marker == 0 and magic == 0x00000C49:
            return AbsoluteFloatStroke.read(stream)

        raise ValueError(
            f"unknown stroke encoding at {stream.tell()}: marker={marker:#x}"
        )


def parse_bink(path: str | os.PathLike[str]) -> Bink:
    """Read and parse a Kobo/Nebo ``ink.bink`` file."""
    with open(path, "rb") as f:
        return parse_bink_bytes(f.read())


def parse_bink_bytes(data: bytes | bytearray | memoryview) -> Bink:
    """Parse BINK data already loaded in memory."""
    return Bink.read(Stream(data))


class Stream:
    def __init__(self, data: bytes):
        self.data = memoryview(data)
        self.pos = 0

    def read(self, n: int) -> bytes:
        start = self.pos
        self.pos += n
        return self.data[start : self.pos]

    def peek(self, n: int) -> bytes:
        return bytes(self.data[self.pos : self.pos + n])

    def read_bytes(self):
        (length,) = self.unpack(struct.Struct("<I"))
        return bytes(self.read(length))

    def read_many(self, parser, count=None):
        if count is None:
            (count,) = self.unpack(struct.Struct("<I"))
        return tuple(parser.read(self) for _ in range(count))

    def unpack(self, s: struct.Struct):
        result = s.unpack_from(self.data, self.pos)
        self.pos += s.size
        return result

    def tell(self) -> int:
        return self.pos

    def seek(self, pos: int):
        self.pos = pos


if __name__ == "__main__":
    bink = parse_bink("neboformat_zip/pages/opwblvme/ink.bink")
    print(f"Parsed {len(bink.strokes)} strokes")
