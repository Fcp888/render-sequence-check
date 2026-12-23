"""Zero-dependency binary header and structural integrity checks for raster frames."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import struct
import zlib

SUPPORTED_EXTENSIONS = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".webp", ".bmp"}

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


def _inspect_tiff(data: bytes, size_bytes: int) -> ImageInfo:
    if len(data) < 8:
        return ImageInfo("tiff", None, None, None, size_bytes, False, "truncated TIFF header")
    bom = data[:2]
    if bom == b"II":
        endian = "<"
    elif bom == b"MM":
        endian = ">"
    else:
        return ImageInfo("tiff", None, None, None, size_bytes, False, "invalid TIFF byte order")
    magic, ifd_offset = struct.unpack_from(endian + "HI", data, 2)
    if magic == 43:
        return ImageInfo("tiff", None, None, None, size_bytes, False, "BigTIFF is not yet parsed by stdlib reader")
    if magic != 42:
        return ImageInfo("tiff", None, None, None, size_bytes, False, "invalid TIFF magic number")
    if ifd_offset + 2 > len(data):
        return ImageInfo("tiff", None, None, None, size_bytes, False, "truncated TIFF IFD offset")
    count = struct.unpack_from(endian + "H", data, ifd_offset)[0]
    pos = ifd_offset + 2
    if pos + count * 12 > len(data):
        return ImageInfo("tiff", None, None, None, size_bytes, False, "truncated TIFF IFD entries")
    width = height = samples = bits = None
    for idx in range(count):
        tag, field_type, num_vals, raw_val = struct.unpack_from(endian + "HHII", data, pos + idx * 12)
        if field_type == 3 and num_vals == 1:
            val = struct.unpack_from(endian + "H", data, pos + idx * 12 + 8)[0]
        elif field_type == 4 and num_vals == 1:
            val = raw_val
        elif field_type == 3 and num_vals > 1 and raw_val + 2 <= len(data):
            val = struct.unpack_from(endian + "H", data, raw_val)[0]
        else:
            val = raw_val
        if tag == 256:
            width = val
        elif tag == 257:
            height = val
        elif tag == 258:
            bits = val
        elif tag == 277:
            samples = val
    if not width or not height:
        return ImageInfo("tiff", width, height, None, size_bytes, False, "missing TIFF dimensions")
    mode = f"CH{samples or 1}x{bits or 8}"
    return ImageInfo("tiff", int(width), int(height), mode, size_bytes, True)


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
    try:
        data = path.read_bytes()
    except OSError as exc:
        return ImageInfo(path.suffix.lower().lstrip("."), None, None, None, size_bytes, False, f"read error: {exc}")

    ext = path.suffix.lower()
    if ext == ".png":
        info = _inspect_png(data, size_bytes)
    elif ext in {".jpg", ".jpeg"}:
        info = _inspect_jpeg(data, size_bytes)
    elif ext in {".tif", ".tiff"}:
        info = _inspect_tiff(data, size_bytes)
    elif ext == ".webp":
        info = _inspect_webp(data, size_bytes)
    elif ext == ".bmp":
        info = _inspect_bmp(data, size_bytes)
    else:
        return ImageInfo(ext.lstrip("."), None, None, None, size_bytes, False, f"unsupported format: {ext}")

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
