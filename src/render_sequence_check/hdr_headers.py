"""Zero-dependency mmap-friendly header parsers for OpenEXR and TIFF/BigTIFF."""

from __future__ import annotations

import mmap
import struct

from .inspect_image import ImageInfo

EXR_COMPRESSION = (
    "NONE", "RLE", "ZIPS", "ZIP", "PIZ", "PXR24", "B44", "B44A",
    "DWAA", "DWAB", "HTJ2K256", "HTJ2K32", "LJ2K", "ZSTD",
)
EXR_PIXEL_TYPES = ("UINT", "HALF", "FLOAT")
EXR_TILED, EXR_LONG_NAMES, EXR_DEEP, EXR_MULTIPART = 0x200, 0x400, 0x800, 0x1000
TIFF_FIELD_SIZES = (0, 1, 1, 2, 4, 8, 1, 1, 2, 4, 8, 4, 8, 4, 0, 0, 8, 8, 8)
TIFF_UNSIGNED_FORMATS = {3: "H", 4: "I", 16: "Q"}
TIFF_REQUIRED_TAGS = (256, 257, 258, 273, 277, 279, 324, 325)
TIFF_BLOCK_TAGS = (273, 279, 324, 325)


def _exr_name(data: bytes | mmap.mmap, pos: int, end: int, limit: int) -> tuple[bytes, int]:
    stop = data.find(b"\0", pos, min(end, pos + limit + 1))
    if stop < 0:
        raise ValueError("truncated or overlong EXR name")
    return data[pos:stop], stop + 1


def _exr_mode(data: bytes | mmap.mmap, pos: int, end: int, limit: int) -> str:
    channels = {}
    while pos < end:
        name, pos = _exr_name(data, pos, end, limit)
        if not name:
            if pos != end or not channels:
                raise ValueError("invalid EXR channel list")
            break
        if pos + 16 > end:
            raise ValueError("truncated EXR channel record")
        pixel, linear, xs, ys = struct.unpack_from("<iB3xii", data, pos)
        pos += 16
        if not 0 <= pixel < len(EXR_PIXEL_TYPES) or linear > 1 or min(xs, ys) < 1:
            raise ValueError("invalid EXR channel record")
        if name in channels or len(channels) >= 4096:
            raise ValueError("duplicate or excessive EXR channels")
        channels[name] = EXR_PIXEL_TYPES[pixel]
    else:
        raise ValueError("truncated EXR channel list")

    # Normalize file order for sequence mode comparisons.
    if len(set(channels.values())) == 1:
        for common in ("RGB", "RGBA", "Y", "YA"):
            if channels.keys() == {c.encode() for c in common}:
                return f"{common} {next(iter(channels.values()))}"
    labels = []
    for name, pixel_type in sorted(channels.items()):
        # Untrusted layer names also appear in terminal output.
        label = name.decode("utf-8", "backslashreplace")
        if not label.isprintable():
            label = repr(label)[1:-1]
        labels.append(f"{label} {pixel_type}")
    return ", ".join(labels)


def _exr_layout(flags: int) -> str:
    if flags & EXR_MULTIPART:
        return "multipart with deep data (first part)" if flags & EXR_DEEP else "multipart (first part)"
    if flags & EXR_DEEP:
        return "deep"
    return "tiled" if flags & EXR_TILED else "scanline"


def _inspect_exr(data: bytes | mmap.mmap, size_bytes: int) -> ImageInfo:
    """Check each part header and report the first part's image metadata."""
    if len(data) < 8:
        return ImageInfo("exr", None, None, None, size_bytes, False, "truncated EXR header")
    magic, version = struct.unpack_from("<II", data)
    if magic != 20000630:
        return ImageInfo("exr", None, None, None, size_bytes, False, "invalid EXR magic")
    flags = version & ~0xFF
    if (version & 0xFF) != 2 or flags & ~(EXR_TILED | EXR_LONG_NAMES | EXR_DEEP | EXR_MULTIPART):
        return ImageInfo("exr", None, None, None, size_bytes, False, "unsupported EXR version or flags")
    if flags & EXR_TILED and flags & (EXR_DEEP | EXR_MULTIPART):
        return ImageInfo("exr", None, None, None, size_bytes, False, "invalid EXR tiled flags")
    limit = 255 if flags & EXR_LONG_NAMES else 31
    layout = _exr_layout(flags)

    pos = 8
    first = None
    seen = set()
    width = height = mode = compression = None
    try:
        # Bound work across all parts. Skip unknown attribute payloads without copying.
        for _ in range(65536):
            if pos == len(data):
                raise ValueError("truncated EXR header (missing terminator)")
            name, pos = _exr_name(data, pos, len(data), limit)
            if not name:
                if not seen and first is not None:
                    return first  # empty header ends a multipart header list
                for required in (b"dataWindow", b"channels", b"compression"):
                    if required not in seen:
                        raise ValueError(f"missing EXR {required.decode()}")
                if first is None:
                    first = ImageInfo(
                        "exr", width, height, mode, size_bytes, True,
                        compression=compression, layout=layout,
                    )
                if not flags & EXR_MULTIPART:
                    return first
                seen.clear()
                continue
            if name in seen:
                raise ValueError("duplicate EXR attribute")
            seen.add(name)
            kind, pos = _exr_name(data, pos, len(data), limit)
            if not kind:
                raise ValueError("empty EXR attribute type")
            if pos + 4 > len(data):
                raise ValueError("truncated EXR attribute size")
            length = struct.unpack_from("<i", data, pos)[0]
            pos += 4
            end = pos + length
            if length < 0:
                raise ValueError("negative EXR attribute size")
            if end > len(data):
                raise ValueError("truncated EXR attribute value")
            if name == b"dataWindow":
                if kind != b"box2i" or length != 16:
                    raise ValueError("invalid EXR dataWindow")
                x0, y0, x1, y1 = struct.unpack_from("<4i", data, pos)
                width, height = x1 - x0 + 1, y1 - y0 + 1
                if min(width, height) < 1:
                    raise ValueError("inverted EXR dataWindow")
            elif name == b"channels":
                if kind != b"chlist":
                    raise ValueError("invalid EXR channels type")
                mode = _exr_mode(data, pos, end, limit)
            elif name == b"compression":
                if kind != b"compression" or length != 1 or data[pos] >= len(EXR_COMPRESSION):
                    raise ValueError("invalid EXR compression")
                compression = EXR_COMPRESSION[data[pos]]
            pos = end
        raise ValueError("EXR header attribute limit exceeded")
    except ValueError as exc:
        return ImageInfo("exr", None, None, None, size_bytes, False, str(exc))


def _inspect_tiff(data: bytes | mmap.mmap, size_bytes: int) -> ImageInfo:
    if len(data) < 8:
        return ImageInfo("tiff", None, None, None, size_bytes, False, "truncated TIFF header")
    bom = data[:2]
    if bom == b"II":
        endian = "<"
    elif bom == b"MM":
        endian = ">"
    else:
        return ImageInfo("tiff", None, None, None, size_bytes, False, "invalid TIFF byte order")
    magic = struct.unpack_from(endian + "H", data, 2)[0]
    if magic == 43:
        if len(data) < 16:
            return ImageInfo("tiff", None, None, None, size_bytes, False, "truncated BigTIFF header")
        offset_size, reserved, ifd_offset = struct.unpack_from(endian + "HHQ", data, 4)
        if offset_size != 8 or reserved:
            return ImageInfo("tiff", None, None, None, size_bytes, False, "invalid BigTIFF offset size or reserved field")
        header_size, count_fmt, offset_fmt = 16, "Q", "Q"
    elif magic == 42:
        ifd_offset = struct.unpack_from(endian + "I", data, 4)[0]
        header_size, count_fmt, offset_fmt = 8, "H", "I"
    else:
        return ImageInfo("tiff", None, None, None, size_bytes, False, "invalid TIFF magic number")

    offset = struct.Struct(endian + offset_fmt)
    entry = struct.Struct(endian + "HH" + offset_fmt)
    pos = ifd_offset + struct.calcsize(count_fmt)
    if ifd_offset < header_size or pos > len(data):
        return ImageInfo("tiff", None, None, None, size_bytes, False, "truncated TIFF IFD offset")
    count = struct.unpack_from(endian + count_fmt, data, ifd_offset)[0]
    stride = entry.size + offset.size
    next_pos = pos + count * stride
    if next_pos + offset.size > len(data):
        return ImageInfo("tiff", None, None, None, size_bytes, False, "truncated TIFF IFD entries")
    if count > 65536:  # Tag IDs are 16-bit, including in BigTIFF.
        return ImageInfo("tiff", None, None, None, size_bytes, False, "excessive TIFF IFD entries")
    next_ifd = offset.unpack_from(data, next_pos)[0]
    if next_ifd and not header_size <= next_ifd <= len(data) - struct.calcsize(count_fmt):
        return ImageInfo("tiff", None, None, None, size_bytes, False, "invalid next TIFF IFD offset")

    values = {}
    blocks = {}
    for start in range(pos, next_pos, stride):
        tag, field_type, n = entry.unpack_from(data, start)
        value_pos = start + entry.size
        length = n * TIFF_FIELD_SIZES[field_type] if field_type < len(TIFF_FIELD_SIZES) else 0
        if length > offset.size:
            value_pos = offset.unpack_from(data, value_pos)[0]
            if value_pos < header_size or value_pos + length > len(data):
                return ImageInfo("tiff", None, None, None, size_bytes, False, "truncated TIFF field data")
        if tag not in TIFF_REQUIRED_TAGS:
            continue
        if field_type not in TIFF_UNSIGNED_FORMATS or not n or tag in values or tag in blocks:
            return ImageInfo("tiff", None, None, None, size_bytes, False, f"invalid TIFF tag {tag}")
        if tag in TIFF_BLOCK_TAGS:
            blocks[tag] = (value_pos, n, struct.Struct(endian + TIFF_UNSIGNED_FORMATS[field_type]))
            continue
        if tag != 258 and n != 1:
            return ImageInfo("tiff", None, None, None, size_bytes, False, f"invalid TIFF tag count {tag}")
        # Inline values begin at the first byte of the slot, even in big-endian files.
        values[tag] = struct.unpack_from(endian + TIFF_UNSIGNED_FORMATS[field_type], data, value_pos)[0]
        if not values[tag]:
            return ImageInfo("tiff", None, None, None, size_bytes, False, f"zero TIFF tag {tag}")

    width, height = values.get(256), values.get(257)
    if not width or not height:
        return ImageInfo("tiff", width, height, None, size_bytes, False, "missing TIFF dimensions")
    # Read paired strip/tile arrays in place, including LONG8 byte counts.
    for offsets, lengths in ((273, 279), (324, 325)):
        if offsets not in blocks or lengths not in blocks:
            continue
        off_pos, off_count, off_type = blocks[offsets]
        len_pos, len_count, len_type = blocks[lengths]
        if off_count != len_count:
            return ImageInfo("tiff", width, height, None, size_bytes, False, "mismatched TIFF block counts")
        for i in range(off_count):
            start = off_type.unpack_from(data, off_pos + i * off_type.size)[0]
            length = len_type.unpack_from(data, len_pos + i * len_type.size)[0]
            if start + length > len(data) or (length and start < header_size):
                return ImageInfo("tiff", width, height, None, size_bytes, False, "truncated TIFF strip or tile")
    mode = f"CH{values.get(277, 1)}x{values.get(258, 8)}"
    return ImageInfo("tiff", width, height, mode, size_bytes, True)
