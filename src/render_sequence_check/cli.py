"""CLI entrypoint for render-sequence-check."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys

from . import __version__
from .report import html_report, terminal
from .sequence import scan_directory, write_demo_sequence


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="render-sequence-check",
        description="Read-only QA checker for numbered render frames (OpenEXR/PNG/JPEG/TIFF/BigTIFF/WebP/BMP).",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    scan = sub.add_parser("scan", help="Scan a directory of numbered render frames")
    scan.add_argument("directory", type=Path)
    scan.add_argument("--start", type=int, help="Explicit expected first frame number")
    scan.add_argument("--end", type=int, help="Explicit expected last frame number")
    scan.add_argument("--ext", help="Comma-separated extensions, e.g. png,jpg")
    scan.add_argument("--decode", action="store_true", help="Decode pixels with Pillow if installed (EXR stays header-only)")
    scan.add_argument("--check-duplicates", action="store_true", help="Flag byte-identical consecutive frames")
    scan.add_argument("--tiny-ratio", type=float, default=0.10, help="Warn if size < ratio * median (default 0.10)")
    scan.add_argument("--report", type=Path, help="Write standalone offline HTML report (refuses overwrite)")
    scan.add_argument("--force", action="store_true", help="Allow overwriting --report")
    scan.add_argument("--json", action="store_true", help="Emit JSON to stdout")
    scan.add_argument("--no-color", action="store_true", help="Disable ANSI color codes")

    demo = sub.add_parser("demo", help="Generate a synthetic 60-frame sequence with deliberate defects")
    demo.add_argument("directory", type=Path)
    demo.add_argument("--frames", type=int, default=60)
    return parser


def main(argv: list[str] | None = None) -> int:
    if sys.platform == "win32":
        for stream in (sys.stdout, sys.stderr):
            if hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "demo":
            if args.frames < 10:
                raise ValueError("--frames must be at least 10")
            out = write_demo_sequence(args.directory, args.frames)
            print(f"Generated synthetic demo sequence ({args.frames} expected frames) in {out}")
            return 0

        if not (0 < args.tiny_ratio < 1):
            raise ValueError("--tiny-ratio must be between 0 and 1")
        exts = {item.strip() for item in args.ext.split(",") if item.strip()} if args.ext else None
        result = scan_directory(
            args.directory,
            start=args.start,
            end=args.end,
            extensions=exts,
            full_decode=args.decode,
            check_duplicates=args.check_duplicates,
            tiny_ratio=args.tiny_ratio,
        )
        if args.report:
            if args.report.exists() and not args.force:
                raise ValueError(f"report already exists (use --force): {args.report}")
            args.report.parent.mkdir(parents=True, exist_ok=True)
            args.report.write_text(html_report(result), encoding="utf-8")

        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            use_color = sys.stdout.isatty() and not args.no_color and "NO_COLOR" not in os.environ
            print(terminal(result, color=use_color))
        return 1 if (result["error_count"] > 0 or result["warning_count"] > 0) else 0
    except (ValueError, OSError) as exc:
        if getattr(args, "json", False):
            print(json.dumps({"error": str(exc)}, ensure_ascii=False))
        else:
            print(f"error: {exc}", file=sys.stderr)
        return 2
