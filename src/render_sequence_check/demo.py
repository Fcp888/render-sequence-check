"""Synthetic PNG sequence generator for demos and automated tests."""

from __future__ import annotations

from pathlib import Path
import struct
import zlib


def make_png(width: int, height: int, rgb: tuple[int, int, int], *, alpha: bool = False, seed: int = 0) -> bytes:
    """Create a valid minimal PNG with deterministic visual variation using Python stdlib only."""
    def chunk(ctype: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(payload, zlib.crc32(ctype)) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + ctype + payload + struct.pack(">I", crc)

    color_type = 6 if alpha else 2
    ihdr = struct.pack(">IIBBBBB", width, height, 8, color_type, 0, 0, 0)
    rows = bytearray()
    r, g, b = rgb
    for y in range(height):
        rows.append(0)  # filter type None
        for x in range(width):
            shift = (x + y + seed * 3) % 32
            rows.append((r + shift) & 0xFF)
            rows.append((g + ((x * 2 + seed) % 24)) & 0xFF)
            rows.append((b + (y % 20)) & 0xFF)
            if alpha:
                rows.append(255)
    idat = zlib.compress(bytes(rows), level=6)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


def write_demo_sequence(target: Path, frame_count: int = 60) -> Path:
    """Generate a synthetic render sequence with realistic defects for testing and demos."""
    target.mkdir(parents=True, exist_ok=True)
    missing = {12, 13, 14}
    for num in range(1, frame_count + 1):
        if num in missing:
            continue
        name = f"shot_{num:04d}.png"
        if num == 27:
            # Truncated / corrupt PNG (missing IEND and half of IDAT)
            raw = make_png(128, 72, (40, 110, 190), seed=num)
            (target / name).write_bytes(raw[: len(raw) // 2])
        elif num == 39:
            # Resolution mismatch
            (target / name).write_bytes(make_png(120, 72, (40, 110, 190), seed=num))
        elif num == 45:
            # Duplicate frame number with alternate padding
            (target / name).write_bytes(make_png(128, 72, (40, 110, 190), seed=num))
            (target / "shot_45.png").write_bytes(make_png(128, 72, (45, 115, 190), seed=num + 1))
        elif num == 52:
            # Mode mismatch (RGBA instead of RGB)
            (target / name).write_bytes(make_png(128, 72, (40, 110, 190), alpha=True, seed=num))
        else:
            (target / name).write_bytes(make_png(128, 72, (40, 110, 190), seed=num))
    return target
