"""Frame inspection dispatcher with zero-dependency header checks and optional Pillow decode."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

SUPPORTED_EXTENSIONS = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".webp", ".bmp", ".exr"}
MAX_RASTER_BYTES = 128 * 1024 * 1024  # 128 MiB conservative guard against accidental OOM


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


def _decode_with_pillow(path: Path, info: ImageInfo, size_bytes: int) -> ImageInfo:
    """Run a full pixel decode when Pillow is installed; return header info otherwise."""
    try:
        from PIL import Image  # type: ignore
    except ImportError:
        return info
    try:
        with Image.open(path) as img:
            img.load()
            return ImageInfo(info.fmt, img.width, img.height, img.mode, size_bytes, True)
    except Exception as exc:  # pragma: no cover - Pillow-dependent error message
        return ImageInfo(info.fmt, info.width, info.height, info.mode, size_bytes, False, f"decode failed: {exc}")


def inspect_frame(path: Path, full_decode: bool = False) -> ImageInfo:
    """Validate frame header/structure and optionally run a full Pillow decode."""
    import mmap

    from .hdr_headers import _inspect_exr, _inspect_tiff
    from .raster_headers import _inspect_bmp, _inspect_jpeg, _inspect_png, _inspect_webp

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
        elif ext in {".png", ".jpg", ".jpeg", ".webp", ".bmp"}:
            if size_bytes > MAX_RASTER_BYTES:
                return ImageInfo(
                    ext.lstrip("."),
                    None,
                    None,
                    None,
                    size_bytes,
                    False,
                    f"file too large for safe in-memory raster inspection ({size_bytes} bytes > {MAX_RASTER_BYTES} byte limit)",
                )
            data = path.read_bytes()
            if ext == ".png":
                info = _inspect_png(data, size_bytes)
            elif ext in {".jpg", ".jpeg"}:
                info = _inspect_jpeg(data, size_bytes)
            elif ext == ".webp":
                info = _inspect_webp(data, size_bytes)
            else:
                info = _inspect_bmp(data, size_bytes)
        else:
            return ImageInfo(ext.lstrip("."), None, None, None, size_bytes, False, f"unsupported format: {ext}")
    except (OSError, ValueError, OverflowError) as exc:
        return ImageInfo(ext.lstrip("."), None, None, None, size_bytes, False, f"read error: {exc}")

    if info.ok and full_decode:
        return _decode_with_pillow(path, info, size_bytes)
    return info


def __getattr__(name: str) -> Any:
    # Backwards-compatible access for callers importing header helpers from inspect_image.
    if name in {"_inspect_exr", "_inspect_tiff"}:
        from . import hdr_headers

        return getattr(hdr_headers, name)
    if name in {"_inspect_png", "_inspect_jpeg", "_inspect_bmp", "_inspect_webp"}:
        from . import raster_headers

        return getattr(raster_headers, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
