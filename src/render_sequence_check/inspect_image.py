"""Zero-dependency binary header and structural integrity checks for raster frames."""

from __future__ import annotations

from dataclasses import dataclass
import mmap
from pathlib import Path
import struct
import zlib

SUPPORTED_EXTENSIONS = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".webp", ".bmp", ".exr"}

PNG_SIG = b"\x89PNG\r\n\x1a\n"
PNG_COLOR_TYPES = {
    0: "GRAY",
    2: "RGB",
    3: "INDEXED",
    4: "GRAYA",
    6: "RGBA",
}


@dataclass(frozen=True)
class ImageInfo:
    fmt: str
    width: int | None
    height: int | None
    mode: str | None
    size_bytes: int
    ok: bool
    error: str | None = None
    compression: str | None = None
    layout: str | None = None


def _inspect_png(data: bytes, size_bytes: int) -> ImageInfo:
    if len(data) < 8 or data[:8] != PNG_SIG:
        return ImageInfo("png", None, None, None, size_bytes, False, "invalid PNG signature")
    pos = 8
    width = height = None
    mode = None
    saw_idat = False
    saw_iend = False
    while pos < len(data):
        if pos + 12 > len(data):
            return ImageInfo("png", width, height, mode, size_bytes, False, "truncated PNG chunk header")
        length = struct.unpack_from(">I", data, pos)[0]
        ctype = data[pos + 4 : pos + 8]
        data_start = pos + 8
        data_end = data_start + length
        crc_end = data_end + 4
        if crc_end > len(data):
            return ImageInfo("png", width, height, mode, size_bytes, False, f"truncated PNG chunk {ctype.decode('ascii', 'replace')}")
        payload = data[data_start:data_end]
        expected_crc = struct.unpack_from(">I", data, data_end)[0]
        actual_crc = zlib.crc32(ctype)
        actual_crc = zlib.crc32(payload, actual_crc) & 0xFFFFFFFF
        if actual_crc != expected_crc:
            return ImageInfo("png", width, height, mode, size_bytes, False, f"CRC mismatch in PNG chunk {ctype.decode('ascii', 'replace')}")
        if ctype == b"IHDR":
            if length != 13:
                return ImageInfo("png", width, height, mode, size_bytes, False, "invalid IHDR length")
            width, height, bit_depth, color_type = struct.unpack_from(">IIBB", payload, 0)
            if width < 1 or height < 1:
                return ImageInfo("png", width, height, mode, size_bytes, False, "zero PNG dimension")
            base_mode = PNG_COLOR_TYPES.get(color_type, f"TYPE{color_type}")
            mode = f"{base_mode}{bit_depth}"
        elif ctype == b"IDAT":
            saw_idat = True
        elif ctype == b"IEND":
            saw_iend = True
            break
        pos = crc_end
    if width is None or height is None:
        return ImageInfo("png", None, None, None, size_bytes, False, "missing IHDR chunk")
    if not saw_idat:
        return ImageInfo("png", width, height, mode, size_bytes, False, "missing IDAT image data")
    if not saw_iend:
        return ImageInfo("png", width, height, mode, size_bytes, False, "missing IEND terminator (truncated)")
    return ImageInfo("png", width, height, mode, size_bytes, True)


def _inspect_jpeg(data: bytes, size_bytes: int) -> ImageInfo:
    if len(data) < 4 or data[:2] != b"\xff\xd8":
        return ImageInfo("jpeg", None, None, None, size_bytes, False, "invalid JPEG SOI header")
    pos = 2
    width = height = None
    mode = None
    saw_sos = False
    sof_markers = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}
    while pos < len(data):
        if data[pos] != 0xFF:
            return ImageInfo("jpeg", width, height, mode, size_bytes, False, "corrupt JPEG marker alignment")
        while pos < len(data) and data[pos] == 0xFF:
            pos += 1
        if pos >= len(data):
            break
        marker = data[pos]
        pos += 1
        if marker == 0xD9:  # EOI
            break
        if marker == 0x01 or 0xD0 <= marker <= 0xD7:
            continue
        if pos + 2 > len(data):
            return ImageInfo("jpeg", width, height, mode, size_bytes, False, "truncated JPEG segment length")
        seg_len = struct.unpack_from(">H", data, pos)[0]
        if seg_len < 2 or pos + seg_len > len(data):
            return ImageInfo("jpeg", width, height, mode, size_bytes, False, "truncated JPEG segment payload")
        if marker in sof_markers and seg_len >= 8:
            precision, h, w, components = struct.unpack_from(">BHHB", data, pos + 2)
            width, height = w, h
            comp_label = {1: "GRAY", 3: "YCBCR", 4: "CMYK"}.get(components, f"CH{components}")
            mode = f"{comp_label}{precision}"
        if marker == 0xDA:  # SOS — scan data follows until EOI
            saw_sos = True
            break
        pos += seg_len
    if width is None or height is None or width < 1 or height < 1:
        return ImageInfo("jpeg", width, height, mode, size_bytes, False, "missing or invalid JPEG SOF header")
    if not saw_sos:
        return ImageInfo("jpeg", width, height, mode, size_bytes, False, "missing JPEG scan data (SOS)")
    if not data.rstrip(b"\x00").endswith(b"\xff\xd9"):
        return ImageInfo("jpeg", width, height, mode, size_bytes, False, "missing JPEG EOI terminator (truncated)")
    return ImageInfo("jpeg", width, height, mode, size_bytes, True)


EXR_COMPRESSION = (
    "NONE", "RLE", "ZIPS", "ZIP", "PIZ", "PXR24", "B44", "B44A",
    "DWAA", "DWAB", "HTJ2K256", "HTJ2K32", "LJ2K", "ZSTD",
)
EXR_PIXEL_TYPES = ("UINT", "HALF", "FLOAT")
EXR_TILED, EXR_LONG_NAMES, EXR_DEEP, EXR_MULTIPART = 0x200, 0x400, 0x800, 0x1000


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
    if flags & EXR_MULTIPART:
        layout = "multipart with deep data (first part)" if flags & EXR_DEEP else "multipart (first part)"
    elif flags & EXR_DEEP:
        layout = "deep"
    else:
        layout = "tiled" if flags & EXR_TILED else "scanline"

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

    # Field sizes indexed by TIFF type. Private types have unknown storage.
    sizes = (0, 1, 1, 2, 4, 8, 1, 1, 2, 4, 8, 4, 8, 4, 0, 0, 8, 8, 8)
    unsigned = {3: "H", 4: "I", 16: "Q"}
    values = {}
    blocks = {}
    for start in range(pos, next_pos, stride):
        tag, field_type, n = entry.unpack_from(data, start)
        value_pos = start + entry.size
        length = n * sizes[field_type] if field_type < len(sizes) else 0
        if length > offset.size:
            value_pos = offset.unpack_from(data, value_pos)[0]
            if value_pos < header_size or value_pos + length > len(data):
                return ImageInfo("tiff", None, None, None, size_bytes, False, "truncated TIFF field data")
        if tag not in (256, 257, 258, 273, 277, 279, 324, 325):
            continue
        if field_type not in unsigned or not n or tag in values or tag in blocks:
            return ImageInfo("tiff", None, None, None, size_bytes, False, f"invalid TIFF tag {tag}")
        if tag in (273, 279, 324, 325):
            blocks[tag] = (value_pos, n, struct.Struct(endian + unsigned[field_type]))
            continue
        if tag != 258 and n != 1:
            return ImageInfo("tiff", None, None, None, size_bytes, False, f"invalid TIFF tag count {tag}")
        # Inline values begin at the first byte of the slot, even in big-endian files.
        values[tag] = struct.unpack_from(endian + unsigned[field_type], data, value_pos)[0]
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


def _inspect_bmp(data: bytes, size_bytes: int) -> ImageInfo:
    if len(data) < 26 or data[:2] != b"BM":
        return ImageInfo("bmp", None, None, None, size_bytes, False, "invalid BMP header")
    declared = struct.unpack_from("<I", data, 2)[0]
    if declared > size_bytes:
        return ImageInfo("bmp", None, None, None, size_bytes, False, "truncated BMP payload")
    dib_size = struct.unpack_from("<I", data, 14)[0]
    if dib_size == 12 and len(data) >= 26:
        width, height, _, bpp = struct.unpack_from("<HHHH", data, 18)
    elif len(data) >= 30:
        width, height, _, bpp = struct.unpack_from("<iiHH", data, 18)
        height = abs(height)
    else:
        return ImageInfo("bmp", None, None, None, size_bytes, False, "truncated BMP DIB header")
    if width < 1 or height < 1:
        return ImageInfo("bmp", width, height, None, size_bytes, False, "invalid BMP dimension")
    return ImageInfo("bmp", width, height, f"BPP{bpp}", size_bytes, True)


def _inspect_webp(data: bytes, size_bytes: int) -> ImageInfo:
    if len(data) < 16 or data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        return ImageInfo("webp", None, None, None, size_bytes, False, "invalid WebP RIFF header")
    riff_size = struct.unpack_from("<I", data, 4)[0]
    if riff_size + 8 > size_bytes:
        return ImageInfo("webp", None, None, None, size_bytes, False, "truncated WebP RIFF container")
    chunk = data[12:16]
    if chunk == b"VP8X" and len(data) >= 30:
        flags = data[20]
        width = 1 + int.from_bytes(data[24:27], "little")
        height = 1 + int.from_bytes(data[27:30], "little")
        mode = "RGBA" if (flags & 0x10) else "RGB"
        return ImageInfo("webp", width, height, mode, size_bytes, True)
    if chunk == b"VP8L" and len(data) >= 25 and data[20] == 0x2F:
        b0, b1, b2, b3 = data[21:25]
        width = 1 + (((b1 & 0x3F) << 8) | b0)
        height = 1 + (((b3 & 0x0F) << 10) | (b2 << 2) | ((b1 & 0xC0) >> 6))
        alpha = bool(b3 & 0x10)
        return ImageInfo("webp", width, height, "RGBA" if alpha else "RGB", size_bytes, True)
    if chunk == b"VP8 " and len(data) >= 30 and data[23:26] == b"\x9d\x01\x2a":
        width = struct.unpack_from("<H", data, 26)[0] & 0x3FFF
        height = struct.unpack_from("<H", data, 28)[0] & 0x3FFF
        return ImageInfo("webp", width, height, "RGB", size_bytes, True)
    return ImageInfo("webp", None, None, None, size_bytes, False, "unsupported or truncated WebP chunk")


def inspect_frame(path: Path, full_decode: bool = False) -> ImageInfo:
    """Validate frame header/structure and optionally run a full Pillow decode."""
    try:
        stat = path.stat()
    except OSError as exc:
        return ImageInfo("unknown", None, None, None, 0, False, f"unreadable file: {exc}")
    size_bytes = stat.st_size
    if size_bytes == 0:
        return ImageInfo(path.suffix.lower().lstrip("."), None, None, None, 0, False, "zero-byte file")
    ext = path.suffix.lower()
    try:
        if ext in {".exr", ".tif", ".tiff"}:
            # Access only the header/IFD pages, even for multi-gigabyte frames.
            with path.open("rb") as fh, mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ) as data:
                if ext == ".exr":
                    return _inspect_exr(data, size_bytes)
                info = _inspect_tiff(data, size_bytes)
        elif ext == ".png":
            info = _inspect_png(path.read_bytes(), size_bytes)
        elif ext in {".jpg", ".jpeg"}:
            info = _inspect_jpeg(path.read_bytes(), size_bytes)
        elif ext == ".webp":
            info = _inspect_webp(path.read_bytes(), size_bytes)
        elif ext == ".bmp":
            info = _inspect_bmp(path.read_bytes(), size_bytes)
        else:
            return ImageInfo(ext.lstrip("."), None, None, None, size_bytes, False, f"unsupported format: {ext}")
    except (OSError, ValueError, OverflowError) as exc:
        return ImageInfo(ext.lstrip("."), None, None, None, size_bytes, False, f"read error: {exc}")

    if info.ok and full_decode:
        try:
            from PIL import Image  # type: ignore
        except ImportError:
            return info
        try:
            with Image.open(path) as img:
                img.load()
                mode = img.mode
                return ImageInfo(info.fmt, img.width, img.height, mode, size_bytes, True)
        except Exception as exc:  # pragma: no cover - Pillow-dependent error message
            return ImageInfo(info.fmt, info.width, info.height, info.mode, size_bytes, False, f"decode failed: {exc}")
    return info
