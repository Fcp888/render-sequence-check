"""Terminal output and standalone offline HTML visual timeline report."""

from __future__ import annotations

from collections import defaultdict
from html import escape

from .analysis import compress_ranges
from .inspect_image import SUPPORTED_EXTENSIONS


def _finding_location(finding: dict, fallback: str) -> str:
    return finding["path"] or (f"frame {finding['frame']}" if finding["frame"] is not None else fallback)


def _next_steps_lines(result: dict) -> list[str]:
    lines = ["", "NEXT STEPS"]
    if not result["sequences"]:
        unnumbered = result.get("unnumbered_files") or []
        if unnumbered:
            sample = ", ".join(unnumbered[:5])
            extra = f" (+{len(unnumbered) - 5} more)" if len(unnumbered) > 5 else ""
            lines.append(
                f"  Found {len(unnumbered)} matching image file(s) without trailing frame numbers: {sample}{extra}"
            )
            lines.append("  Rename frames with a numeric suffix (e.g. shot_0001.png) and scan again.")
        else:
            supported = ", ".join(sorted(SUPPORTED_EXTENSIONS))
            lines.append("  Check the folder path and make sure files end with frame numbers (e.g. shot_0001.png).")
            lines.append(f"  Supported extensions: {supported}")
            lines.append("  Try a sample sequence: render-sequence-check demo ./demo-seq")
        return lines

    action_taken = False
    for seq in result["sequences"]:
        label = seq["prefix"] or "<digits>"
        if seq["missing_ranges"]:
            action_taken = True
            lines.append(f"  Re-render missing frames ({label}): {', '.join(seq['missing_ranges'])}")
        bad_frames = [
            f["frame"]
            for f in seq["findings"]
            if f["code"] in {"corrupt", "zero_byte"} and f["frame"] is not None
        ]
        if bad_frames:
            action_taken = True
            lines.append(f"  Re-render corrupt/zero-byte frames ({label}): {', '.join(compress_ranges(bad_frames))}")

    if result["warning_count"] > 0:
        action_taken = True
        lines.append("  Review warnings above (size/mode/padding/duplicate/tiny/stuck frames) before compositing.")

    if not action_taken:
        lines.append("  Ready to composite: no missing, corrupt, or mismatched frames found.")

    if result.get("decode_requested") and not result.get("full_decode"):
        lines.append("  Pixel decode skipped: Pillow is not installed (header checks only).")
        lines.append('  Install with: pip install "render-sequence-check[full]"  (or: pip install pillow)')
    elif result.get("full_decode") and any(
        fi["fmt"] == "exr"
        for seq in result["sequences"]
        for fr in seq["frames"]
        for fi in fr["files"]
    ):
        lines.append("  Note: OpenEXR frames are always checked at header level only.")
    return lines


def terminal(result: dict, color: bool = False) -> str:
    def paint(code: str, text: str) -> str:
        return f"\033[{code}m{text}\033[0m" if color else text

    lines = [
        f"RENDER SEQUENCE CHECK   {result['sequence_count']} sequence(s)   "
        f"{paint('91', str(result['error_count']) + ' error(s)')}   "
        f"{paint('93', str(result['warning_count']) + ' warning(s)')}"
    ]
    if not result["sequences"]:
        lines.append("No numbered image sequences found.")
        lines.extend(_next_steps_lines(result))
        return "\n".join(lines)

    for seq in result["sequences"]:
        label = seq["prefix"] or "<digits>"
        size = seq["majority_size"] or "unknown"
        mode = seq["majority_mode"] or "unknown"
        lines.append(
            f"\n{label}[{seq['expected_start']}-{seq['expected_end']}]  "
            f"{seq['observed_count']}/{seq['expected_count']} frames  {size} {mode}"
        )
        if seq["missing_ranges"]:
            lines.append("  MISSING  " + ", ".join(seq["missing_ranges"]))
        for finding in seq["findings"]:
            sev = finding["severity"].upper()
            tag = paint("91" if sev == "ERROR" else "93", f"{sev:<5}")
            where = _finding_location(finding, "-")
            lines.append(f"  {tag}  {finding['code']:<18}  {where:<20}  {finding['detail']}")

    lines.extend(_next_steps_lines(result))
    return "\n".join(lines)


def html_report(result: dict) -> str:
    def e(val: object) -> str:
        return escape(str(val), quote=True)

    def match_attr(tags) -> str:
        return f'data-match="{e(" ".join(sorted(tags)))}"'

    sections: list[str] = []
    for seq in result["sequences"]:
        prefix = seq["prefix"] or "(digits)"
        # A frame may have both errors and warnings, regardless of its display color.
        matches = defaultdict(set)
        categories = set()
        rows = []
        for finding in seq["findings"]:
            sev = finding["severity"]
            tags = {sev}
            if finding["code"] == "missing":
                tags.add("missing")
            matches[finding["frame"]].update(tags)
            categories.update(tags)
            where = _finding_location(finding, "sequence")
            rows.append(
                f'<tr {match_attr(tags)}><td><span class="badge {e(sev)}">{e(sev.upper())}</span></td>'
                f'<td><code>{e(finding["code"])}</code></td>'
                f'<td><code>{e(where)}</code></td>'
                f'<td>{e(finding["detail"])}</td></tr>'
            )

        cells = []
        for f in seq["frames"]:
            cls = f["status"]
            tip_parts = [f"Frame {f['frame']} ({cls.upper()})"]
            if f["issues"]:
                tip_parts.append(", ".join(f["issues"]))
            for fi in f["files"]:
                dim = f"{fi['width']}x{fi['height']}" if fi["width"] and fi["height"] else "?"
                meta = " · ".join(filter(None, (fi["mode"], fi.get("compression"), fi.get("layout"))))
                tip_parts.append(f"{fi['name']} · {dim} {meta} · {fi['bytes']:,} B")
            tip = e(" | ".join(tip_parts))
            attr = match_attr(matches.get(f["frame"], ()))
            cells.append(f'<span class="cell {e(cls)}" {attr} title="{tip}">{e(f["frame"])}</span>')

        missing_html = (
            f'<p class="missing-note">Missing ranges: <strong>{e(", ".join(seq["missing_ranges"]))}</strong></p>'
            if seq["missing_ranges"]
            else '<p class="ok-note">No missing frames in expected range.</p>'
        )
        findings_table = (
            '<table><thead><tr><th>Level</th><th>Check</th><th>Location</th><th>Detail</th></tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table>'
            if rows
            else '<p class="ok-note">All checks passed for this sequence.</p>'
        )
        sections.append(
            f'<section class="card" {match_attr(categories)}>'
            f'<div class="seq-head"><h2><code>{e(prefix)}</code> '
            f'<span class="range">[{seq["expected_start"]}–{seq["expected_end"]}]</span></h2>'
            f'<span class="meta">{seq["observed_count"]}/{seq["expected_count"]} frames · '
            f'{e(seq["majority_size"] or "?")} · {e(seq["majority_mode"] or "?")} · '
            f'median {seq["median_bytes"]:,} B</span></div>'
            f'{missing_html}'
            f'<div class="legend">'
            f'<span><i class="cell ok"></i>OK</span>'
            f'<span><i class="cell warn"></i>Warning</span>'
            f'<span><i class="cell missing"></i>Missing</span>'
            f'<span><i class="cell error"></i>Corrupt</span>'
            f'</div>'
            f'<div class="timeline">{"".join(cells)}</div>'
            f'{findings_table}'
            f'</section>'
        )

    if sections:
        body = """
<input type="radio" name="filter" id="all" checked><label for="all">All frames</label>
<input type="radio" name="filter" id="error"><label for="error">Errors</label>
<input type="radio" name="filter" id="warn"><label for="warn">Warnings</label>
<input type="radio" name="filter" id="missing"><label for="missing">Missing frames</label>
<div class="results">
""" + "\n".join(sections) + '<p class="empty">No matching findings.</p></div>'
    else:
        body = '<section class="card"><p>No numbered image sequences found.</p></section>'
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Render Sequence Check · QA Report</title>
<style>
:root{{color-scheme:dark;--bg:#0b111c;--card:#121a29;--line:#223047;--fg:#e6edf7;--muted:#8fa3bf;--ok:#14805e;--warn:#e09a2b;--err:#c53030}}
*{{box-sizing:border-box}}
body{{margin:0;padding:28px 32px;background:var(--bg);color:var(--fg);font:14px/1.5 system-ui,-apple-system,sans-serif}}
header{{max-width:1180px;margin:0 auto 20px}}
.kicker{{color:#63b3ed;font-size:12px;font-weight:700;letter-spacing:.08em;text-transform:uppercase}}
h1{{margin:6px 0 4px;font-size:26px}}
.sub{{color:var(--muted);margin:0 0 16px;font-size:13px;overflow-wrap:anywhere}}
.kpis{{display:grid;grid-template-columns:repeat(4,minmax(130px,1fr));gap:12px;margin-bottom:20px}}
.kpi{{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px 14px}}
.kpi span{{display:block;font-size:12px;color:var(--muted)}}
.kpi b{{font-size:24px;font-weight:700}}
.kpi.err b{{color:#fc8181}}
.kpi.warn b{{color:#f6e05e}}
.kpi.ok b{{color:#68d391}}
main{{max-width:1180px;margin:0 auto;display:flex;flex-wrap:wrap;gap:8px}}
input[type=radio]{{position:absolute;opacity:0;width:1px;height:1px}}
label{{cursor:pointer;padding:6px 14px;border:1px solid var(--line);border-radius:20px;font-weight:600}}
label:hover{{border-color:#63b3ed}}
input:checked+label{{background:#90cdf4;color:#0b111c}}
input:focus-visible+label{{outline:2px solid white;outline-offset:3px}}
.results{{display:grid;grid-template-columns:minmax(0,1fr);gap:18px;width:100%;margin-top:8px}}
#error:checked ~ .results [data-match]:not([data-match~="error"]),
#warn:checked ~ .results [data-match]:not([data-match~="warn"]),
#missing:checked ~ .results [data-match]:not([data-match~="missing"]),
#warn:checked ~ .results .missing-note,
input:not(#all):checked ~ .results .ok-note,
#all:checked ~ .results .empty,
#error:checked ~ .results .card[data-match~="error"] ~ .empty,
#warn:checked ~ .results .card[data-match~="warn"] ~ .empty,
#missing:checked ~ .results .card[data-match~="missing"] ~ .empty{{display:none}}
.empty{{color:var(--muted)}}
.card{{width:100%;overflow-wrap:anywhere;background:var(--card);border:1px solid var(--line);border-radius:12px;padding:18px 20px}}
.seq-head{{display:flex;justify-content:space-between;align-items:baseline;flex-wrap:wrap;gap:8px;margin-bottom:8px}}
h2{{margin:0;font-size:18px}}
.range,.meta{{color:var(--muted);font-size:13px}}
.missing-note{{margin:4px 0 12px;color:#feb2b2;background:rgba(197,48,48,.16);border-left:3px solid #fc8181;padding:6px 10px;border-radius:4px}}
.ok-note{{margin:4px 0 12px;color:#9ae6b4}}
.legend{{display:flex;flex-wrap:wrap;gap:16px;font-size:12px;color:var(--muted);margin-bottom:10px}}
.legend span{{display:inline-flex;align-items:center;gap:6px}}
.timeline{{display:grid;grid-template-columns:repeat(auto-fill,minmax(48px,1fr));gap:4px;margin-bottom:16px}}
.cell{{display:inline-flex;align-items:center;justify-content:center;height:28px;border-radius:5px;font-size:11px;font-variant-numeric:tabular-nums;font-weight:600;color:#fff}}
.legend .cell{{width:12px;height:12px;border-radius:3px}}
.cell.ok{{background:var(--ok)}}
.cell.warn{{background:var(--warn);color:#0b111c}}
.cell.error{{background:var(--err)}}
.cell.missing{{background:rgba(197,48,48,.2);border:1px dashed #fc8181;color:#feb2b2}}
table{{width:100%;border-collapse:collapse;font-size:13px;margin-top:8px}}
th,td{{text-align:left;padding:8px 10px;border-top:1px solid var(--line);vertical-align:top}}
th{{color:var(--muted);font-weight:600;border-top:none}}
code{{font-family:ui-monospace,SFMono-Regular,Consolas,monospace;font-size:12.5px}}
.badge{{display:inline-block;padding:2px 7px;border-radius:999px;font-size:11px;font-weight:700}}
.badge.error{{background:rgba(252,129,129,.18);color:#feb2b2}}
.badge.warn{{background:rgba(246,224,94,.16);color:#faf089}}
footer{{max-width:1180px;margin:18px auto 0;color:var(--muted);font-size:12px}}
@media(max-width:680px){{
  body{{padding:16px}}
  .kpis{{grid-template-columns:repeat(2,minmax(0,1fr))}}
  .card{{padding:12px;overflow-x:auto}}
  th,td{{padding:6px 4px}}
}}
@media print{{
  body{{background:#fff;color:#111;padding:12px}}
  .kpi,.card{{background:#fff;border-color:#ccc}}
  .cell.missing{{background:#fee;color:#900}}
}}
</style>
</head>
<body>
<header>
  <div class="kicker">render-sequence-check · offline qa report</div>
  <h1>Frame Sequence Timeline</h1>
  <p class="sub">Directory: <code>{e(result["directory"])}</code> · Read-only audit · Zero external requests</p>
  <div class="kpis">
    <div class="kpi"><span>Sequences</span><b>{result["sequence_count"]}</b></div>
    <div class="kpi ok"><span>Frames found</span><b>{sum(s["observed_count"] for s in result["sequences"])}</b></div>
    <div class="kpi err"><span>Errors</span><b>{result["error_count"]}</b></div>
    <div class="kpi warn"><span>Warnings</span><b>{result["warning_count"]}</b></div>
  </div>
</header>
<main>{body}</main>
<footer>Generated locally by render-sequence-check. Never deletes or duplicates frames. Review paths before sharing publicly.</footer>
</body>
</html>
"""
