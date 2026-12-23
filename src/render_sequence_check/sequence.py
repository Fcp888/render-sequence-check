"""Sequence discovery, pattern grouping, and directory scan entrypoint."""

from __future__ import annotations

from collections import defaultdict
import importlib.util
from pathlib import Path
import re
import sys
import unicodedata

from .analysis import Finding, analyze_sequence, compress_ranges
from .demo import make_png, write_demo_sequence
from .inspect_image import SUPPORTED_EXTENSIONS

# Matches trailing frame number before extension:
#   shot_0001.png -> prefix="shot_", digits="0001", suffix=".png"
#   render.1001.tif -> prefix="render.", digits="1001", suffix=".tif"
#   frame001.jpg -> prefix="frame", digits="001", suffix=".jpg"
FRAME_PATTERN = re.compile(r"^(.*?)(\d+)$")

__all__ = [
    "FRAME_PATTERN",
    "Finding",
    "analyze_sequence",
    "compress_ranges",
    "discover_sequences",
    "make_png",
    "scan_directory",
    "write_demo_sequence",
]


def _group_key(path: Path) -> tuple[str, int, str] | None:
    m = FRAME_PATTERN.match(path.stem)
    if not m:
        return None
    prefix, digits = m.group(1), m.group(2)
    return (prefix, int(digits), digits)


def discover_sequences(
    root: Path,
    allowed_extensions: set[str],
) -> tuple[dict[tuple[str, str], list[tuple[int, str, Path]]], list[str]]:
    """Group numbered frames by normalized prefix; skip macOS AppleDouble sidecars."""
    # Group by (parent_name, NFC prefix) so mixed extensions or NFD/NFC names collide honestly.
    buckets: dict[tuple[str, str], list[tuple[int, str, Path]]] = defaultdict(list)
    unnumbered: list[str] = []

    for entry in sorted(root.iterdir(), key=lambda p: (p.name.casefold(), p.name)):
        if not entry.is_file() or entry.name.startswith("._") or entry.suffix.lower() not in allowed_extensions:
            continue
        parsed = _group_key(entry)
        if parsed is None:
            unnumbered.append(entry.name)
            continue
        prefix, num, digits = parsed
        buckets[(str(root.name), unicodedata.normalize("NFC", prefix))].append((num, digits, entry))

    return buckets, unnumbered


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
    if not root.exists():
        raise ValueError(f"directory not found: {root} (check the path and quote paths containing spaces)")
    if not root.is_dir():
        raise ValueError(f"path is not a directory: {root} (pass the folder containing your render frames)")
    if start is not None and end is not None and end < start:
        raise ValueError(f"--end ({end}) must be greater than or equal to --start ({start})")

    if extensions:
        normalized = {e.lower() if e.startswith(".") else f".{e.lower()}" for e in extensions}
        unsupported = sorted(normalized - SUPPORTED_EXTENSIONS)
        if unsupported:
            supported_list = ", ".join(sorted(SUPPORTED_EXTENSIONS))
            print(
                f"warning: unsupported extension(s) ignored: {', '.join(unsupported)} (supported: {supported_list})",
                file=sys.stderr,
            )
        allowed = normalized & SUPPORTED_EXTENSIONS
    else:
        allowed = SUPPORTED_EXTENSIONS

    buckets, unnumbered = discover_sequences(root, allowed)

    sequences: list[dict] = []
    total_errors = 0
    total_warnings = 0

    for (_, prefix), items in sorted(buckets.items(), key=lambda kv: kv[0][1].casefold()):
        seq = analyze_sequence(
            root,
            prefix,
            items,
            start=start,
            end=end,
            full_decode=full_decode,
            check_duplicates=check_duplicates,
            tiny_ratio=tiny_ratio,
        )
        total_errors += seq["error_count"]
        total_warnings += seq["warning_count"]
        sequences.append(seq)

    pillow_available = importlib.util.find_spec("PIL") is not None
    if full_decode and not pillow_available:
        print(
            "warning: Pillow not installed; --decode skipped pixel decoding (header checks only). "
            'Install with: pip install "render-sequence-check[full]" or pip install pillow',
            file=sys.stderr,
        )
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
