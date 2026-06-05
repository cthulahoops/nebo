from dataclasses import dataclass
import struct


class BinaryStruct:
    STRUCT: struct.Struct

    @classmethod
    def read(cls, reader):
        return cls(*reader.unpack(cls.STRUCT))


@dataclass(frozen=True, slots=True)
class Bink:
    header: "BinkHeader"
    channel: tuple["Channel", ...]
    layouts: tuple["LayoutEntry", ...]
    strokes: tuple["Stroke", ...]
    footer: "BinkFooter"

    @classmethod
    def read(cls, stream):
        header = BinkHeader.read(stream)

        if header.magic != b"BINK":
            raise ValueError(header.magic)

        channels = stream.read_many(Channel, header.channel_count)
        layouts = stream.read_many(LayoutEntry)

        (
            unknown_scale_x,
            unknown_scale_y,
            unknown_count_or_dim,
            separator_or_flags,
        ) = stream.unpack(struct.Struct("<IIIB"))

        strokes = stream.read_many(Stroke)
        footer = BinkFooter.read(stream)

        return cls(header, channels, layouts, strokes, footer)


@dataclass(frozen=True, slots=True)
class BinkHeader(BinaryStruct):
    STRUCT = struct.Struct("<4s10sII")

    magic: bytes
    unknown_0: int
    channel_count: int
    unknown_1: int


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

    def value_text(self) -> str | None:
        if not self.value:
            return None
        try:
            return self.value.decode("utf-8")
        except UnicodeDecodeError:
            return None


@dataclass(frozen=True, slots=True)
class PenMapping:
    pen_id: str
    ranges: tuple[tuple[int, int], ...]


@dataclass(frozen=True, slots=True)
class BinkFooter:
    unknown_0: int
    records: tuple[FooterRecord, ...]
    trailer: bytes

    @classmethod
    def read(cls, stream):
        (unknown_0,) = stream.unpack(struct.Struct("<I"))

        records = stream.read_many(FooterRecord)
        trailer = bytes(stream.read(len(stream.data) - stream.tell()))
        return cls(unknown_0, tuple(records), trailer)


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
        if marker == 0x80000000:
            return CompressedInt16DeltaStroke.read(stream)

        magic = struct.unpack_from("<I", stream.data, stream.tell() + 12)[0]
        if marker == 0 and magic == 0x00000C49:
            return AbsoluteFloatStroke.read(stream)

        raise ValueError(
            f"unknown stroke encoding at {stream.tell()}: marker={marker:#x}"
        )


class Stream:
    def __init__(self, data: bytes):
        print("Length: ", len(data))
        self.data = memoryview(data)
        self.pos = 0

    def read(self, n: int) -> bytes:
        start = self.pos
        self.pos += n
        return self.data[start : self.pos]

    def read_bytes(self):
        (length,) = stream.unpack(struct.Struct("<I"))
        return bytes(stream.read(length))

    def read_many(stream, parser, count=None):
        if not count:
            (count,) = stream.unpack(struct.Struct("<I"))
        return tuple(parser.read(stream) for _ in range(count))

    def unpack(self, s: struct.Struct):
        result = s.unpack_from(self.data, self.pos)
        self.pos += s.size
        return result

    def tell(self) -> int:
        return self.pos

    def seek(self, pos: int):
        self.pos = pos


if __name__ == "__main__":
    f = open("neboformat_zip/pages/opwblvme/ink.bink", "rb")

    stream = Stream(f.read())

    bink = Bink.read(stream)
    print(bink.footer.trailer)
    print("Final offset:", stream.tell())
