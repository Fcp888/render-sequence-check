"""Terminal output and standalone offline HTML visual timeline report."""

from __future__ import annotations

from html import escape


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
            where = finding["path"] or (f"frame {finding['frame']}" if finding["frame"] is not None else "-")
            lines.append(f"  {tag}  {finding['code']:<18}  {where:<20}  {finding['detail']}")
    return "\n".join(lines)


def html_report(result: dict) -> str:
    def e(val: object) -> str:
        return escape(str(val), quote=True)

    sections: list[str] = []
    for seq in result["sequences"]:
        prefix = seq["prefix"] or "(digits)"
        cells = []
        for f in seq["frames"]:
            cls = "missing" if f["status"] == "missing" else f["status"]
            tip_parts = [f"Frame {f['frame']} ({cls.upper()})"]
            if f["issues"]:
                tip_parts.append(", ".join(f["issues"]))
            for fi in f["files"]:
                dim = f"{fi['width']}x{fi['height']}" if fi["width"] and fi["height"] else "?"
                tip_parts.append(f"{fi['name']} · {dim} {fi['mode'] or ''} · {fi['bytes']:,} B")
            tip = e(" | ".join(tip_parts))
            cells.append(f'<span class="cell {cls}" title="{tip}">{f["frame"]}</span>')

        rows = []
        for finding in seq["findings"]:
            sev = finding["severity"]
            where = finding["path"] or (f"frame {finding['frame']}" if finding["frame"] is not None else "sequence")
            rows.append(
                f'<tr><td><span class="badge {e(sev)}">{e(sev.upper())}</span></td>'
                f'<td><code>{e(finding["code"])}</code></td>'
                f'<td><code>{e(where)}</code></td>'
                f'<td>{e(finding["detail"])}</td></tr>'
            )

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
            f'<section class="card">'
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

    body = "\n".join(sections) if sections else '<section class="card"><p>No numbered image sequences found.</p></section>'
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Render Sequence Check · QA Report</title>
<style>
:root{{color-scheme:dark;--bg:#0b111c;--card:#121a29;--line:#223047;--fg:#e6edf7;--muted:#8fa3bf;--ok:#14805e;--warn:#b7791f;--err:#c53030}}
*{{box-sizing:border-box}}
body{{margin:0;padding:28px 32px;background:var(--bg);color:var(--fg);font:14px/1.5 system-ui,-apple-system,sans-serif}}
header{{max-width:1180px;margin:0 auto 20px}}
.kicker{{color:#63b3ed;font-size:12px;font-weight:700;letter-spacing:.08em;text-transform:uppercase}}
h1{{margin:6px 0 4px;font-size:26px}}
.sub{{color:var(--muted);margin:0 0 16px;font-size:13px}}
.kpis{{display:grid;grid-template-columns:repeat(4,minmax(130px,1fr));gap:12px;margin-bottom:20px}}
.kpi{{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px 14px}}
.kpi span{{display:block;font-size:12px;color:var(--muted)}}
.kpi b{{font-size:24px;font-weight:700}}
.kpi.err b{{color:#fc8181}}
.kpi.warn b{{color:#f6e05e}}
.kpi.ok b{{color:#68d391}}
main{{max-width:1180px;margin:0 auto;display:flex;flex-direction:column;gap:18px}}
.card{{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:18px 20px}}
.seq-head{{display:flex;justify-content:space-between;align-items:baseline;flex-wrap:wrap;gap:8px;margin-bottom:8px}}
h2{{margin:0;font-size:18px}}
.range,.meta{{color:var(--muted);font-size:13px}}
.missing-note{{margin:4px 0 12px;color:#feb2b2;background:rgba(197,48,48,.16);border-left:3px solid #fc8181;padding:6px 10px;border-radius:4px}}
.ok-note{{margin:4px 0 12px;color:#9ae6b4}}
.legend{{display:flex;gap:16px;font-size:12px;color:var(--muted);margin-bottom:10px}}
.legend span{{display:inline-flex;align-items:center;gap:6px}}
.timeline{{display:grid;grid-template-columns:repeat(auto-fill,minmax(36px,1fr));gap:4px;margin-bottom:16px}}
.cell{{display:inline-flex;align-items:center;justify-content:center;height:28px;border-radius:5px;font-size:11px;font-variant-numeric:tabular-nums;font-weight:600;color:#fff}}
.legend .cell{{width:12px;height:12px;border-radius:3px}}
.cell.ok{{background:var(--ok)}}
.cell.warn{{background:var(--warn)}}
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
