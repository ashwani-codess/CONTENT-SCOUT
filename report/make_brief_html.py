"""Turn one night's brief (JSON, same shape as make_brief_pdf.py's SAMPLE) into an HTML page
that Google Drive converts into a designed Google Doc (colour tables + chart images).

    python make_brief_html.py brief.json out.html

Charts are images from quickchart.io built from public scout numbers and idea IDs only
(never idea titles). Standard library only.
"""

from __future__ import annotations

import html
import json
import sys
import urllib.parse
from datetime import date

NAVY, MUTED, PANEL = "#1F2A44", "#6B7280", "#F6F7F9"
A_COL, B_COL = "#2F6FDE", "#7B4FD6"
VERDICT = {"Do now": "#2E9E5B", "Later": "#E0A100", "Skip": "#9AA0A6"}
STATUS = {"Open": "#2F6FDE", "In progress": "#E0A100", "Done": "#2E9E5B", "Dropped": "#9AA0A6"}
TH = f"background:{PANEL};text-align:left"


def e(t) -> str:
    return html.escape(str(t if t is not None else ""))


def nice_date(v) -> str:
    try:
        d = date.fromisoformat(str(v)[:10])
    except ValueError:
        return str(v or "")
    return f"{d.strftime('%a')} {d.day} {d.strftime('%b')}"


def chart(cfg: dict, w=700, h=300) -> str:
    c = urllib.parse.quote(json.dumps(cfg, separators=(",", ":")))
    return f'<img src="https://quickchart.io/chart?w={w}&h={h}&bkg=white&c={c}" width="620">'


def bars(labels, values, colors, xmax, w=700, h=None) -> str:
    h = h or max(140, 34 * len(labels) + 50)
    return chart({"type": "horizontalBar",
                  "data": {"labels": labels, "datasets": [{"data": values, "backgroundColor": colors}]},
                  "options": {"legend": {"display": False},
                              "plugins": {"datalabels": {"anchor": "end", "align": "right", "color": "#1F2433"}},
                              "scales": {"xAxes": [{"ticks": {"min": 0, "max": xmax}}]}}}, w, h)


def table(head, rows, widths=None) -> str:
    widths = widths or [""] * len(head)
    th = "".join(f'<th width="{w}%" style="{TH}">{e(h)}</th>' if w else f'<th style="{TH}">{e(h)}</th>'
                 for h, w in zip(head, widths))
    body = "".join("<tr>" + "".join(c if str(c).startswith("<td") else f"<td>{e(c)}</td>" for c in r) + "</tr>"
                   for r in rows)
    return f'<table border="1" cellpadding="5" style="border-collapse:collapse;width:100%"><tr>{th}</tr>{body}</table>'


def badge(text, col) -> str:
    return f'<td style="background:{col};color:white"><b>{e(text)}</b></td>'


def build(d: dict) -> str:
    out = [f'<html><body style="font-family:Arial;color:#1F2433">',
           f'<h1 style="color:{NAVY}">{e(d.get("title") or "Morning Brief " + d["date"])}</h1>',
           f'<p style="color:{MUTED}">{e(" · ".join(x for x in (d.get("mode"), d.get("status"), d.get("status_note")) if x))}</p>']
    kp = d.get("kpis", [])[:4]
    if kp:
        cells = "".join(f'<td style="background:{PANEL};padding:10px;border:1px solid #FFFFFF">'
                        f'<b style="font-size:20pt">{e(k.get("value"))}</b><br><span style="color:{MUTED}">{e(k.get("label"))}</span></td>'
                        for k in kp)
        out.append(f'<table style="border-collapse:collapse;width:100%"><tr>{cells}</tr></table>')

    if d.get("priorities"):
        out.append("<h2>Top priorities (carry over until done)</h2>")
        out.append(table(["#", "Task", "Why", "Due", "Effort", "Status"],
                         [[p.get("rank"), p.get("task"), p.get("why"), nice_date(p.get("due")), p.get("effort"),
                           badge(p.get("status", "Open"), STATUS.get(p.get("status", "Open"), A_COL))]
                          for p in d["priorities"][:8]], [4, 30, 34, 12, 9, 11]))
    if d.get("next_actions"):
        out.append("<h2>Aaj ka kaam</h2><ol>" + "".join(f"<li>{e(a)}</li>" for a in d["next_actions"][:5]) + "</ol>")

    if isinstance(d.get("days_to_launch"), int):
        t = date.fromisoformat(d["date"][:10])
        phase = "Research" if t <= date(2026, 12, 20) else ("Launch prep" if t <= date(2026, 12, 31) else "Live")
        cell = lambda name, col, on: (f'<td style="padding:8px;background:{col};color:white;'
                                      f'{"border:3px solid #1F2433" if on else "border:1px solid white"}"><b>{name}</b></td>')
        out.append(f'<h2>Road to launch: {d["days_to_launch"]} days to 1 Jan</h2>'
                   '<table style="border-collapse:collapse;width:100%"><tr>'
                   + cell("Research · to 20 Dec", A_COL, phase == "Research")
                   + cell("Launch prep · 21–31 Dec", "#E0A100", phase == "Launch prep")
                   + cell("Live · from 1 Jan", "#2E9E5B", phase == "Live")
                   + f'</tr></table><p style="color:{MUTED}">Outlined box = where we are today.</p>')

    ideas = sorted(d.get("ideas", []), key=lambda i: float(i.get("score") or 0), reverse=True)[:12]
    if ideas:
        out.append("<h2>Ideas: do now, later, or skip</h2>")
        out.append(bars([i.get("id") for i in ideas], [float(i.get("score") or 0) for i in ideas],
                        [VERDICT.get(i.get("verdict"), "#9AA0A6") for i in ideas], 10))
        rows = []
        for i in ideas:
            s = float(i.get("score") or 0)
            bar = f'<td><span style="color:{VERDICT.get(i.get("verdict"), "#9AA0A6")}">{"█" * int(round(s))}</span> {s:.1f}</td>'
            rows.append([i.get("id"), f'{i.get("title")} ({i.get("channel", "")}, {i.get("format", "")})', i.get("hook"), bar,
                         badge(i.get("verdict", "Later"), VERDICT.get(i.get("verdict"), "#9AA0A6"))])
        out.append(table(["ID", "Idea", "Hook", "Score", "Verdict"], rows, [12, 38, 30, 11, 9]))
        out.append(f'<p style="color:{MUTED}">Comment "approve &lt;ID&gt;" or "reject &lt;ID&gt;" in the Morning Brief.</p>')

    topics = d.get("topics", [])
    if topics:
        out.append("<h2>Where the opportunity is</h2>"
                   f'<p style="color:{MUTED}">Score 0–100 = 60% demand (views/day of the top videos) + 40% share from channels under 100k subscribers.</p>')
        for ch, name, col in (("A", "Channel A — Tech Explainer", A_COL), ("B", "Channel B — Graphics Engineer", B_COL)):
            tt = sorted([t for t in topics if t.get("channel") == ch], key=lambda t: float(t.get("score") or 0), reverse=True)[:8]
            if tt:
                labels = [f'{t["topic"]}' + (f' ({"+" if t.get("change", 0) > 0 else ""}{t["change"]:.0f})'
                                             if isinstance(t.get("change"), (int, float)) and t.get("change") else "") for t in tt]
                out.append(f"<h3>{e(name)}</h3>" + bars(labels, [float(t.get("score") or 0) for t in tt], [col] * len(tt), 100))

    for ch, name in (("A", "Channel A — Tech Explainer"), ("B", "Channel B — Graphics Engineer")):
        items = (d.get("trends") or {}).get(ch, [])[:6]
        if items:
            out.append(f"<h2>Trends · {e(name)}</h2>")
            out.append(table(["Item", "Signal", "What's working"], [[t.get("title"), t.get("signal"), t.get("working")] for t in items], [42, 24, 34]))

    for r in d.get("research", []):
        pts = "".join(f"<li>{e(p)}</li>" for p in r.get("points", [])[:5])
        out.append(f'<h2>Research: {e(r.get("topic"))}</h2><table style="border-collapse:collapse;width:100%"><tr>'
                   f'<td style="background:{PANEL};padding:10px"><b>{e(r.get("headline"))}</b><ul>{pts}</ul></td></tr></table>')

    if d.get("schedule"):
        out.append("<h2>Next 7 days</h2>")
        out.append(table(["Date", "Phase", "Night research", "Your task", "Content due"],
                         [[nice_date(s.get("date")), s.get("phase"), s.get("research"), s.get("task"), s.get("content")]
                          for s in d["schedule"][:7]], [13, 12, 25, 35, 15]))

    tail = [f'<p style="color:{MUTED}">{e(n)}</p>' for n in d.get("notes", [])]
    links = " · ".join(f'<a href="{e(u)}">{e(k)}</a>' for k, u in d.get("links", {}).items() if str(u).startswith("https://"))
    if links:
        tail.append(f"<p>{links}</p>")
    out += tail + ["</body></html>"]
    return "\n".join(out)


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    page = build(json.load(open(sys.argv[1], encoding="utf-8")))
    open(sys.argv[2], "w", encoding="utf-8").write(page)
    print("wrote", sys.argv[2], len(page), "characters")
