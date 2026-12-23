"""Zero-dependency structural integrity checks for PNG, JPEG, BMP, and WebP."""

from __future__ import annotations

import struct
import zlib

from .inspect_image import ImageInfo

PNG_SIG = b"\x89PNG\r\n\x1a\n"
PNG_COLOR_TYPES = {
    0: "GRAY",
    2: "RGB",
    3: "INDEXED",
    4: "GRAYA",
    6: "RGBA",
}
JPEG_SOF_MARKERS = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}
JPEG_COMP_LABELS = {1: "GRAY", 3: "YCBCR", 4: "CMYK"}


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
            return ImageInfo(
                "png", width, height, mode, size_bytes, False,
                f"truncated PNG chunk {ctype.decode('ascii', 'replace')}",
            )
        payload = data[data_start:data_end]
        expected_crc = struct.unpack_from(">I", data, data_end)[0]
        actual_crc = zlib.crc32(payload, zlib.crc32(ctype)) & 0xFFFFFFFF
        if actual_crc != expected_crc:
            return ImageInfo(
                "png", width, height, mode, size_bytes, False,
                f"CRC mismatch in PNG chunk {ctype.decode('ascii', 'replace')}",
            )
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
        if marker in JPEG_SOF_MARKERS and seg_len >= 8:
            precision, h, w, components = struct.unpack_from(">BHHB", data, pos + 2)
            width, height = w, h
            comp_label = JPEG_COMP_LABELS.get(components, f"CH{components}")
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
