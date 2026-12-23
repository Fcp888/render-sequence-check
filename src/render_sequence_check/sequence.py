"""Sequence discovery, gap/anomaly analysis, and synthetic demo fixture generation."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
import hashlib
from pathlib import Path
import re
import statistics
import struct
import zlib

from .inspect_image import SUPPORTED_EXTENSIONS, inspect_frame

# Matches trailing frame number before extension:
#   shot_0001.png -> prefix="shot_", digits="0001", suffix=".png"
#   render.1001.tif -> prefix="render.", digits="1001", suffix=".tif"
#   frame001.jpg -> prefix="frame", digits="001", suffix=".jpg"
FRAME_PATTERN = re.compile(r"^(.*?)(\d+)$")


@dataclass(frozen=True)
class Finding:
    code: str
    severity: str  # "error" | "warn"
    frame: int | None
    path: str | None
    detail: str


def compress_ranges(numbers: list[int]) -> list[str]:
    if not numbers:
        return []
    ordered = sorted(set(numbers))
    ranges: list[str] = []
    start = prev = ordered[0]
    for num in ordered[1:]:
        if num == prev + 1:
            prev = num
        else:
            ranges.append(f"{start}" if start == prev else f"{start}-{prev}")
            start = prev = num
    ranges.append(f"{start}" if start == prev else f"{start}-{prev}")
    return ranges


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _group_key(path: Path) -> tuple[str, int, str] | None:
    stem = path.stem
    m = FRAME_PATTERN.match(stem)
    if not m:
        return None
    prefix, digits = m.group(1), m.group(2)
    return (prefix, int(digits), digits)


def scan_directory(
    root: Path,
    *,
    start: int | None = None,
    end: int | None = None,
    extensions: set[str] | None = None,
    full_decode: bool = False,
    check_duplicates: bool = False,
    tiny_ratio: float = 0.10,
) -> dict:
    if not root.is_dir():
        raise ValueError(f"directory not found: {root}")
    if start is not None and end is not None and end < start:
        raise ValueError("--end must be greater than or equal to --start")

    allowed = {e.lower() if e.startswith(".") else f".{e.lower()}" for e in (extensions or SUPPORTED_EXTENSIONS)}
    # Group by (parent_rel, prefix) so different extensions with same prefix+number are caught as duplicates.
    buckets: dict[tuple[str, str], list[tuple[int, str, Path]]] = defaultdict(list)
    unnumbered: list[str] = []

    for entry in sorted(root.iterdir(), key=lambda p: (p.name.casefold(), p.name)):
        if not entry.is_file() or entry.name.startswith("._") or entry.suffix.lower() not in allowed:
            continue
        parsed = _group_key(entry)
        if parsed is None:
            unnumbered.append(entry.name)
            continue
        prefix, num, digits = parsed
        import unicodedata
        buckets[(str(root.name), unicodedata.normalize("NFC", prefix))].append((num, digits, entry))

    sequences: list[dict] = []
    total_errors = 0
    total_warnings = 0

    for (_, prefix), items in sorted(buckets.items(), key=lambda kv: kv[0][1].casefold()):
        items.sort(key=lambda t: (t[0], t[2].name.casefold(), t[2].name))
        by_frame: dict[int, list[tuple[str, Path]]] = defaultdict(list)
        for num, digits, path in items:
            by_frame[num].append((digits, path))

        observed_min = min(by_frame)
        observed_max = max(by_frame)
        expected_start = observed_min if start is None else start
        expected_end = observed_max if end is None else end

        findings: list[Finding] = []
        frames_out: list[dict] = []

        # Inspect every actual file
        file_infos: dict[Path, object] = {}
        ok_sizes: list[tuple[int, int]] = []
        ok_modes: list[str] = []
        ok_bytes: list[int] = []
        ok_paddings: list[int] = []

        for num, entries in sorted(by_frame.items()):
            for digits, path in entries:
                info = inspect_frame(path, full_decode=full_decode)
                file_infos[path] = info
                if info.ok:
                    if info.width and info.height:
                        ok_sizes.append((info.width, info.height))
                    if info.mode:
                        ok_modes.append(info.mode)
                    ok_bytes.append(info.size_bytes)
                    ok_paddings.append(len(digits))

        majority_size = Counter(ok_sizes).most_common(1)[0][0] if ok_sizes else None
        majority_mode = Counter(ok_modes).most_common(1)[0][0] if ok_modes else None
        majority_pad = Counter(ok_paddings).most_common(1)[0][0] if ok_paddings else None
        median_bytes = statistics.median(ok_bytes) if ok_bytes else 0

        missing_frames: list[int] = []
        for frame_num in range(expected_start, expected_end + 1):
            entries = by_frame.get(frame_num)
            if not entries:
                missing_frames.append(frame_num)
                findings.append(Finding("missing", "error", frame_num, None, f"missing frame {frame_num}"))
                frames_out.append({"frame": frame_num, "status": "missing", "files": [], "issues": ["missing"]})
                continue

            status = "ok"
            frame_issues: list[str] = []
            frame_files: list[dict] = []

            if len(entries) > 1:
                status = "warn"
                frame_issues.append("duplicate_number")
                names = ", ".join(p.name for _, p in entries)
                findings.append(Finding("duplicate_number", "warn", frame_num, entries[0][1].name, f"multiple files for frame {frame_num}: {names}"))

            for digits, path in entries:
                info = file_infos[path]
                file_issues: list[str] = []
                if not info.ok:
                    status = "error"
                    code = "zero_byte" if info.size_bytes == 0 else "corrupt"
                    file_issues.append(code)
                    findings.append(Finding(code, "error", frame_num, path.name, info.error or "unreadable frame"))
                else:
                    if majority_size and (info.width, info.height) != majority_size:
                        if status == "ok":
                            status = "warn"
                        file_issues.append("size_mismatch")
                        findings.append(
                            Finding(
                                "size_mismatch",
                                "warn",
                                frame_num,
                                path.name,
                                f"{info.width}x{info.height} != sequence majority {majority_size[0]}x{majority_size[1]}",
                            )
                        )
                    if majority_mode and info.mode != majority_mode:
                        if status == "ok":
                            status = "warn"
                        file_issues.append("mode_mismatch")
                        findings.append(
                            Finding(
                                "mode_mismatch",
                                "warn",
                                frame_num,
                                path.name,
                                f"mode {info.mode} != sequence majority {majority_mode}",
                            )
                        )
                    if majority_pad is not None and len(digits) != majority_pad and frame_num >= 0:
                        expected_min_len = len(str(frame_num))
                        if len(digits) < majority_pad or (len(digits) > majority_pad and expected_min_len <= majority_pad):
                            if status == "ok":
                                status = "warn"
                            file_issues.append("padding_mismatch")
                            findings.append(
                                Finding(
                                    "padding_mismatch",
                                    "warn",
                                    frame_num,
                                    path.name,
                                    f"padding width {len(digits)} != majority {majority_pad}",
                                )
                            )
                    if median_bytes > 0 and info.size_bytes < median_bytes * tiny_ratio:
                        if status == "ok":
                            status = "warn"
                        file_issues.append("tiny_outlier")
                        findings.append(
                            Finding(
                                "tiny_outlier",
                                "warn",
                                frame_num,
                                path.name,
                                f"{info.size_bytes:,} B < {int(tiny_ratio * 100)}% of median ({int(median_bytes):,} B)",
                            )
                        )
                frame_issues.extend(file_issues)
                frame_files.append(
                    {
                        "name": path.name,
                        "fmt": info.fmt,
                        "width": info.width,
                        "height": info.height,
                        "mode": info.mode,
                        "compression": info.compression,
                        "layout": info.layout,
                        "bytes": info.size_bytes,
                        "ok": info.ok,
                        "error": info.error,
                    }
                )
            frames_out.append({"frame": frame_num, "status": status, "files": frame_files, "issues": sorted(set(frame_issues))})

        # Optional identical consecutive frame check (by SHA-256 on healthy primary file)
        if check_duplicates:
            prev_hash: str | None = None
            prev_frame: int | None = None
            for frow in frames_out:
                if not frow["files"] or not frow["files"][0]["ok"]:
                    prev_hash = None
                    prev_frame = None
                    continue
                target = root / frow["files"][0]["name"]
                digest = _sha256(target)
                if prev_hash is not None and digest == prev_hash:
                    findings.append(
                        Finding(
                            "identical_prev",
                            "warn",
                            frow["frame"],
                            target.name,
                            f"byte-identical to frame {prev_frame}",
                        )
                    )
                    if frow["status"] == "ok":
                        frow["status"] = "warn"
                    frow["issues"] = sorted(set(frow["issues"] + ["identical_prev"]))
                prev_hash = digest
                prev_frame = frow["frame"]

        # Note any out-of-range frames present outside explicit start..end
        out_of_range = [n for n in sorted(by_frame) if n < expected_start or n > expected_end]
        if out_of_range:
            findings.append(
                Finding(
                    "out_of_range",
                    "warn",
                    None,
                    None,
                    f"frames outside {expected_start}-{expected_end}: {', '.join(compress_ranges(out_of_range))}",
                )
            )

        err_count = sum(1 for f in findings if f.severity == "error")
        warn_count = sum(1 for f in findings if f.severity == "warn")
        total_errors += err_count
        total_warnings += warn_count

        sequences.append(
            {
                "prefix": prefix,
                "expected_start": expected_start,
                "expected_end": expected_end,
                "expected_count": max(0, expected_end - expected_start + 1),
                "observed_count": len(by_frame),
                "file_count": len(items),
                "majority_size": f"{majority_size[0]}x{majority_size[1]}" if majority_size else None,
                "majority_mode": majority_mode,
                "majority_padding": majority_pad,
                "median_bytes": int(median_bytes),
                "missing_ranges": compress_ranges(missing_frames),
                "error_count": err_count,
                "warning_count": warn_count,
                "findings": [asdict(f) for f in findings],
                "frames": frames_out,
            }
        )

    import importlib.util
    pillow_available = importlib.util.find_spec("PIL") is not None
    if full_decode and not pillow_available:
        import sys
        print("warning: Pillow not installed; --decode skipped pixel decoding (header checks only).", file=sys.stderr)
    return {
        "directory": str(root),
        "sequence_count": len(sequences),
        "unnumbered_files": unnumbered,
        "error_count": total_errors,
        "warning_count": total_warnings,
        "full_decode": full_decode and pillow_available,
        "decode_requested": full_decode,
        "check_duplicates": check_duplicates,
        "sequences": sequences,
    }


def make_png(width: int, height: int, rgb: tuple[int, int, int], *, alpha: bool = False, seed: int = 0) -> bytes:
    """Create a valid minimal PNG with deterministic visual variation using Python stdlib only."""
    def chunk(ctype: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(ctype)
        crc = zlib.crc32(payload, crc) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + ctype + payload + struct.pack(">I", crc)

    color_type = 6 if alpha else 2
    ihdr = struct.pack(">IIBBBBB", width, height, 8, color_type, 0, 0, 0)
    rows = bytearray()
    r, g, b = rgb
    for y in range(height):
        rows.append(0)  # filter type None
        for x in range(width):
            shift = ((x + y + seed * 3) % 32)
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
