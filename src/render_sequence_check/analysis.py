"""Per-sequence gap, integrity, consistency, and stuck-frame analysis."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
import hashlib
from pathlib import Path
import statistics

from .inspect_image import ImageInfo, inspect_frame


@dataclass(frozen=True)
class Finding:
    code: str
    severity: str  # "error" | "warn"
    frame: int | None
    path: str | None
    detail: str


@dataclass(frozen=True)
class SequenceBaseline:
    majority_size: tuple[int, int] | None
    majority_mode: str | None
    majority_pad: int | None
    median_bytes: float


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


def _inspect_and_baseline(
    by_frame: dict[int, list[tuple[str, Path]]],
    full_decode: bool,
) -> tuple[dict[Path, ImageInfo], SequenceBaseline]:
    file_infos: dict[Path, ImageInfo] = {}
    ok_sizes: list[tuple[int, int]] = []
    ok_modes: list[str] = []
    ok_bytes: list[int] = []
    ok_paddings: list[int] = []

    for _, entries in sorted(by_frame.items()):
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

    baseline = SequenceBaseline(
        majority_size=Counter(ok_sizes).most_common(1)[0][0] if ok_sizes else None,
        majority_mode=Counter(ok_modes).most_common(1)[0][0] if ok_modes else None,
        majority_pad=Counter(ok_paddings).most_common(1)[0][0] if ok_paddings else None,
        median_bytes=statistics.median(ok_bytes) if ok_bytes else 0,
    )
    return file_infos, baseline


def _check_file(
    frame_num: int,
    digits: str,
    path: Path,
    info: ImageInfo,
    baseline: SequenceBaseline,
    tiny_ratio: float,
) -> tuple[list[Finding], list[str], str]:
    """Return findings, issue codes, and severity ('ok' | 'warn' | 'error') for one file."""
    if not info.ok:
        code = "zero_byte" if info.size_bytes == 0 else "corrupt"
        return [Finding(code, "error", frame_num, path.name, info.error or "unreadable frame")], [code], "error"

    findings: list[Finding] = []
    issues: list[str] = []
    if baseline.majority_size and (info.width, info.height) != baseline.majority_size:
        issues.append("size_mismatch")
        findings.append(
            Finding(
                "size_mismatch",
                "warn",
                frame_num,
                path.name,
                f"{info.width}x{info.height} != sequence majority {baseline.majority_size[0]}x{baseline.majority_size[1]}",
            )
        )
    if baseline.majority_mode and info.mode != baseline.majority_mode:
        issues.append("mode_mismatch")
        findings.append(
            Finding(
                "mode_mismatch",
                "warn",
                frame_num,
                path.name,
                f"mode {info.mode} != sequence majority {baseline.majority_mode}",
            )
        )
    if baseline.majority_pad is not None and len(digits) != baseline.majority_pad and frame_num >= 0:
        expected_min_len = len(str(frame_num))
        if len(digits) < baseline.majority_pad or (len(digits) > baseline.majority_pad and expected_min_len <= baseline.majority_pad):
            issues.append("padding_mismatch")
            findings.append(
                Finding(
                    "padding_mismatch",
                    "warn",
                    frame_num,
                    path.name,
                    f"padding width {len(digits)} != majority {baseline.majority_pad}",
                )
            )
    if baseline.median_bytes > 0 and info.size_bytes < baseline.median_bytes * tiny_ratio:
        issues.append("tiny_outlier")
        findings.append(
            Finding(
                "tiny_outlier",
                "warn",
                frame_num,
                path.name,
                f"{info.size_bytes:,} B < {int(tiny_ratio * 100)}% of median ({int(baseline.median_bytes):,} B)",
            )
        )
    return findings, issues, ("warn" if issues else "ok")


def _flag_identical_consecutive(root: Path, frames_out: list[dict], findings: list[Finding]) -> None:
    """Compare SHA-256 of healthy primary files to spot stuck consecutive frames."""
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


def analyze_sequence(
    root: Path,
    prefix: str,
    items: list[tuple[int, str, Path]],
    *,
    start: int | None,
    end: int | None,
    full_decode: bool,
    check_duplicates: bool,
    tiny_ratio: float,
) -> dict:
    """Run integrity, gap, and consistency analysis on one grouped sequence."""
    items = sorted(items, key=lambda t: (t[0], t[2].name.casefold(), t[2].name))
    by_frame: dict[int, list[tuple[str, Path]]] = defaultdict(list)
    for num, digits, path in items:
        by_frame[num].append((digits, path))

    expected_start = min(by_frame) if start is None else start
    expected_end = max(by_frame) if end is None else end

    file_infos, baseline = _inspect_and_baseline(by_frame, full_decode=full_decode)
    findings: list[Finding] = []
    frames_out: list[dict] = []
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
            findings.append(
                Finding("duplicate_number", "warn", frame_num, entries[0][1].name, f"multiple files for frame {frame_num}: {names}")
            )

        for digits, path in entries:
            info = file_infos[path]
            file_findings, file_issues, file_status = _check_file(frame_num, digits, path, info, baseline, tiny_ratio)
            findings.extend(file_findings)
            frame_issues.extend(file_issues)
            if file_status == "error" or (file_status == "warn" and status == "ok"):
                status = file_status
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

    if check_duplicates:
        _flag_identical_consecutive(root, frames_out, findings)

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
    return {
        "prefix": prefix,
        "expected_start": expected_start,
        "expected_end": expected_end,
        "expected_count": max(0, expected_end - expected_start + 1),
        "observed_count": len(by_frame),
        "file_count": len(items),
        "majority_size": f"{baseline.majority_size[0]}x{baseline.majority_size[1]}" if baseline.majority_size else None,
        "majority_mode": baseline.majority_mode,
        "majority_padding": baseline.majority_pad,
        "median_bytes": int(baseline.median_bytes),
        "missing_ranges": compress_ranges(missing_frames),
        "error_count": err_count,
        "warning_count": warn_count,
        "findings": [asdict(f) for f in findings],
        "frames": frames_out,
    }
