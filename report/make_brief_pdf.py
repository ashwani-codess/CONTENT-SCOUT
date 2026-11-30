"""Turn one night's brief (a JSON file) into a designed PDF report with charts.

    python make_brief_pdf.py brief.json out.pdf

Needs reportlab and matplotlib (pip install reportlab matplotlib). The JSON shape is
documented in SAMPLE at the bottom of this file; every key is optional except "date".
"""

from __future__ import annotations

import io
import json
import os
import sys
from datetime import date

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from reportlab.lib import colors  # noqa: E402
from reportlab.lib.enums import TA_LEFT  # noqa: E402
from reportlab.lib.pagesizes import A4  # noqa: E402
from reportlab.lib.styles import ParagraphStyle  # noqa: E402
from reportlab.lib.units import mm  # noqa: E402
from reportlab.pdfbase import pdfmetrics  # noqa: E402
from reportlab.pdfbase.ttfonts import TTFont  # noqa: E402
from reportlab.platypus import (Image, KeepTogether, PageBreak, Paragraph, SimpleDocTemplate,  # noqa: E402
                                Spacer, Table, TableStyle)

# ------------------------------------------------------------------ look
INK = colors.HexColor("#1F2433")
MUTED = colors.HexColor("#6B7280")
LINE = colors.HexColor("#E5E7EB")
PANEL = colors.HexColor("#F6F7F9")
NAVY = colors.HexColor("#1F2A44")
A_COL, B_COL = "#2F6FDE", "#7B4FD6"
VERDICT = {"Do now": "#2E9E5B", "Later": "#E0A100", "Skip": "#9AA0A6"}
STATUS = {"Open": "#2F6FDE", "In progress": "#E0A100", "Done": "#2E9E5B", "Dropped": "#9AA0A6"}

FONT, BOLD = "Helvetica", "Helvetica-Bold"
for name, path in (("DV", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
                   ("DV-Bold", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")):
    if os.path.exists(path):
        pdfmetrics.registerFont(TTFont(name, path))
if "DV" in pdfmetrics.getRegisteredFontNames():
    FONT, BOLD = "DV", "DV-Bold"
plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 9, "axes.edgecolor": "#C9CDD3",
                     "axes.labelcolor": "#4B5563", "xtick.color": "#4B5563", "ytick.color": "#1F2433"})

S = {
    "h1": ParagraphStyle("h1", fontName=BOLD, fontSize=20, leading=24, textColor=colors.white),
    "sub": ParagraphStyle("sub", fontName=FONT, fontSize=10, leading=13, textColor=colors.HexColor("#D7DCE6")),
    "h2": ParagraphStyle("h2", fontName=BOLD, fontSize=13, leading=16, textColor=INK, spaceBefore=8, spaceAfter=5),
    "body": ParagraphStyle("body", fontName=FONT, fontSize=9.2, leading=12.5, textColor=INK, alignment=TA_LEFT),
    "small": ParagraphStyle("small", fontName=FONT, fontSize=8, leading=10.5, textColor=MUTED),
    "cell": ParagraphStyle("cell", fontName=FONT, fontSize=8.4, leading=10.8, textColor=INK),
    "cellb": ParagraphStyle("cellb", fontName=BOLD, fontSize=8.4, leading=10.8, textColor=INK),
    "kpi": ParagraphStyle("kpi", fontName=BOLD, fontSize=18, leading=21, textColor=INK),
    "kpil": ParagraphStyle("kpil", fontName=FONT, fontSize=7.8, leading=10, textColor=MUTED),
}
W = A4[0] - 30 * mm      # usable width


def esc(t) -> str:
    return (str(t if t is not None else "")).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def P(t, st="body") -> Paragraph:
    return Paragraph(esc(t), S[st])


def pill(text, hexcol) -> Table:
    t = Table([[Paragraph(f'<font color="white"><b>{esc(text)}</b></font>', S["cell"])]])
    t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), colors.HexColor(hexcol)),
                           ("ROUNDEDCORNERS", [6, 6, 6, 6]), ("LEFTPADDING", (0, 0), (-1, -1), 6),
                           ("RIGHTPADDING", (0, 0), (-1, -1), 6), ("TOPPADDING", (0, 0), (-1, -1), 2),
                           ("BOTTOMPADDING", (0, 0), (-1, -1), 3)]))
    return t


def grid(rows, widths, header=True, zebra=True, extra=()) -> Table:
    t = Table(rows, colWidths=widths, repeatRows=1 if header else 0)
    st = [("VALIGN", (0, 0), (-1, -1), "TOP"), ("LINEBELOW", (0, 0), (-1, -1), 0.4, LINE),
          ("LEFTPADDING", (0, 0), (-1, -1), 5), ("RIGHTPADDING", (0, 0), (-1, -1), 5),
          ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]
    if header:
        st += [("BACKGROUND", (0, 0), (-1, 0), PANEL), ("LINEBELOW", (0, 0), (-1, 0), 0.8, colors.HexColor("#C9CDD3"))]
    t.setStyle(TableStyle(st + list(extra)))
    return t


def fig_image(fig, width) -> Image:
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=200, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    buf.seek(0)
    img = Image(buf)
    ratio = img.imageHeight / img.imageWidth
    img.drawWidth, img.drawHeight = width, width * ratio
    return img


def clean_axes(ax):
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    ax.grid(axis="x", color="#EEF0F3", linewidth=0.8)
    ax.set_axisbelow(True)


def nice_date(v) -> str:
    """2026-12-01 -> 'Tue 1 Dec'; anything else unchanged."""
    try:
        d = date.fromisoformat(str(v)[:10])
    except ValueError:
        return str(v or "")
    return f"{d.strftime('%a')} {d.day} {d.strftime('%b')}"


def clip(s, n):
    s = str(s or "")
    return s if len(s) <= n else s[: n - 1] + "…"


# ------------------------------------------------------------------ charts
def topics_chart(topics: list[dict]):
    """Opportunity score per topic, one panel per channel, best first."""
    chans = [c for c in ("A", "B") if any(t.get("channel") == c for t in topics)]
    if not chans:
        return None
    fig, axes = plt.subplots(1, len(chans), figsize=(7.4, 3.5), squeeze=False)
    for ax, c in zip(axes[0], chans):
        rows = sorted([t for t in topics if t.get("channel") == c], key=lambda t: t.get("score", 0), reverse=True)[:8][::-1]
        names = [clip(t["topic"], 24) for t in rows]
        vals = [float(t.get("score") or 0) for t in rows]
        ax.barh(names, vals, color=A_COL if c == "A" else B_COL, height=0.62)
        for y, (v, t) in enumerate(zip(vals, rows)):
            ch = t.get("change")
            lab = f"{v:.0f}" + (f"  ({'+' if ch > 0 else ''}{ch:.0f})" if isinstance(ch, (int, float)) and ch else "")
            ax.text(v + 1, y, lab, va="center", fontsize=8, color="#1F2433")
        ax.set_xlim(0, 100)
        ax.set_title("Channel A — Tech Explainer" if c == "A" else "Channel B — Graphics Engineer",
                     fontsize=9.5, loc="left", color="#1F2433", fontweight="bold")
        ax.set_xlabel("Opportunity score (0–100)")
        clean_axes(ax)
    fig.tight_layout(w_pad=2.5)
    return fig


def ideas_chart(ideas: list[dict]):
    """Every ranked idea, its score, coloured by what to do with it."""
    if not ideas:
        return None
    rows = sorted(ideas, key=lambda i: float(i.get("score") or 0))[-12:]
    h = 0.32 * len(rows) + 0.9
    fig, ax = plt.subplots(figsize=(7.4, h))
    names = [f"{i.get('id', '')}  {clip(i.get('title'), 52)}" for i in rows]
    vals = [float(i.get("score") or 0) for i in rows]
    cols = [VERDICT.get(i.get("verdict"), "#9AA0A6") for i in rows]
    ax.barh(names, vals, color=cols, height=0.62)
    for y, (v, i) in enumerate(zip(vals, rows)):
        ax.text(v + 0.05, y, f"{v:.1f} · {i.get('channel', '')} {i.get('format', '')}", va="center", fontsize=7.8)
    lo = min(vals + [7.0])
    ax.set_xlim(max(0, lo - 0.6), 10.6)
    ax.axvline(8.0, color="#C9CDD3", linestyle="--", linewidth=0.9)
    ax.set_xlabel("Score out of 10 (dashed line: script-ready bar, 8.0)")
    handles = [plt.Rectangle((0, 0), 1, 1, color=c) for c in VERDICT.values()]
    ax.legend(handles, list(VERDICT.keys()), loc="lower right", bbox_to_anchor=(1.0, 1.0), fontsize=7.5, frameon=False, ncol=3)
    clean_axes(ax)
    fig.tight_layout()
    return fig


def countdown_chart(today: str, start="2026-12-01", prep="2026-12-21", launch="2027-01-01"):
    """The road to launch: research, then launch prep, then go-live, with today marked."""
    d0, dp, dl = (date.fromisoformat(x) for x in (start, prep, launch))
    t = date.fromisoformat(today[:10])
    total = (dl - d0).days
    fig, ax = plt.subplots(figsize=(7.4, 1.05))
    ax.barh([0], [(dp - d0).days], left=0, color="#2F6FDE", height=0.42)
    ax.barh([0], [(dl - dp).days], left=(dp - d0).days, color="#E0A100", height=0.42)
    ax.text((dp - d0).days / 2, 0, "Research: trends + dossiers", ha="center", va="center", color="white", fontsize=8, fontweight="bold")
    ax.text((dp - d0).days + (dl - dp).days / 2, 0, "Launch prep: scripts", ha="center", va="center", color="white", fontsize=8, fontweight="bold")
    ax.plot([total], [0], marker="o", markersize=11, color="#2E9E5B")
    ax.text(total, -0.52, "1 Jan: live", ha="center", va="top", fontsize=8, color="#1F2433")
    x = max(-1.2, min(total, (t - d0).days))
    ax.plot([x, x], [-0.36, 0.36], color="#1F2433", linewidth=2)
    ax.text(x, 0.5, "today", ha="center", va="bottom", fontsize=8, color="#1F2433", fontweight="bold")
    for lab, dd in (("1 Dec", d0), ("21 Dec", dp)):
        ax.text((dd - d0).days, -0.52, lab, ha="center", va="top", fontsize=7.5, color="#6B7280")
    ax.set_xlim(-2, total + 2)
    ax.set_ylim(-0.95, 0.85)
    ax.axis("off")
    return fig


# ------------------------------------------------------------------ pages
def header(d: dict) -> Table:
    title = d.get("title") or f"Morning Brief — {d['date']}"
    sub = " · ".join(x for x in (d.get("mode"), d.get("status"), d.get("status_note")) if x)
    t = Table([[Paragraph(esc(title), S["h1"])], [Paragraph(esc(sub), S["sub"])]], colWidths=[W])
    t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), NAVY), ("LEFTPADDING", (0, 0), (-1, -1), 12),
                           ("TOPPADDING", (0, 0), (0, 0), 12), ("BOTTOMPADDING", (0, -1), (-1, -1), 12),
                           ("ROUNDEDCORNERS", [8, 8, 8, 8])]))
    return t


def kpi_row(kpis: list[dict]) -> Table | None:
    if not kpis:
        return None
    kpis = kpis[:4]
    cw = W / len(kpis)
    cells = [[Paragraph(esc(k.get("value")), S["kpi"]), Paragraph(esc(k.get("label")), S["kpil"])] for k in kpis]
    inner = [Table([[c[0]], [c[1]]], colWidths=[cw - 8]) for c in cells]
    for t in inner:
        t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), PANEL), ("LEFTPADDING", (0, 0), (-1, -1), 8),
                               ("TOPPADDING", (0, 0), (0, 0), 7), ("BOTTOMPADDING", (0, -1), (-1, -1), 7),
                               ("ROUNDEDCORNERS", [6, 6, 6, 6])]))
    row = Table([inner], colWidths=[cw] * len(kpis))
    row.setStyle(TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 8)]))
    return row


def build(d: dict, out: str):
    doc = SimpleDocTemplate(out, pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm, topMargin=14 * mm,
                            bottomMargin=14 * mm, title=d.get("title") or "Morning Brief", author="Content HQ")
    story = [header(d), Spacer(1, 8)]
    k = kpi_row(d.get("kpis", []))
    if k:
        story += [k, Spacer(1, 4)]

    pr = d.get("priorities", [])
    if pr:
        rows = [[P("#", "cellb"), P("Top priority (carries over until done)", "cellb"), P("Why", "cellb"),
                 P("Due", "cellb"), P("Effort", "cellb"), P("Status", "cellb")]]
        for p in pr[:8]:
            rows.append([P(p.get("rank"), "cell"), P(p.get("task"), "cellb"), P(p.get("why"), "cell"),
                         P(nice_date(p.get("due")), "cell"), P(p.get("effort"), "cell"),
                         pill(p.get("status", "Open"), STATUS.get(p.get("status", "Open"), "#2F6FDE"))])
        story += [P("Top priorities", "h2"), grid(rows, [8 * mm, 58 * mm, 52 * mm, 20 * mm, 17 * mm, 25 * mm])]

    na = d.get("next_actions", [])
    if na:
        story += [P("Aaj ke next actions", "h2")]
        story += [P(f"{i}. {a}") for i, a in enumerate(na[:5], 1)]

    if isinstance(d.get("days_to_launch"), int):
        story += [P(f"Road to launch: {d['days_to_launch']} days to 1 Jan", "h2"),
                  fig_image(countdown_chart(d["date"]), W)]

    # page 2: what to do, what to skip
    ideas = d.get("ideas", [])
    if ideas:
        story += [PageBreak(), P("Ideas: what to do, what can wait, what to skip", "h2"),
                  P("Green = do now, amber = later, grey = skip. Comment “approve <ID>” or “reject <ID>” in the brief.", "small"),
                  Spacer(1, 4), fig_image(ideas_chart(ideas), W)]
        rows = [[P("ID", "cellb"), P("Idea", "cellb"), P("Hook", "cellb"), P("Score", "cellb"), P("Verdict", "cellb")]]
        for i in sorted(ideas, key=lambda i: float(i.get("score") or 0), reverse=True)[:8]:
            rows.append([P(i.get("id"), "cell"), P(f"{i.get('title')} ({i.get('channel', '')}, {i.get('format', '')})", "cell"),
                         P(i.get("hook"), "cell"), P(i.get("score"), "cellb"),
                         pill(i.get("verdict", "Later"), VERDICT.get(i.get("verdict"), "#9AA0A6"))])
        story += [Spacer(1, 6), P("Top 8 in detail; the rest are in the Ideas Backlog sheet.", "small"), Spacer(1, 3),
                  grid(rows, [20 * mm, 62 * mm, 62 * mm, 13 * mm, 23 * mm])]

    topics = d.get("topics", [])
    if topics:
        f = topics_chart(topics)
        story += [PageBreak(), P("Where the opportunity is", "h2"),
                  P("Score = 60% demand (views/day of a topic's top videos) + 40% share of those videos from channels under "
                    "100k subscribers. Bracket = change since the previous night.", "small"), Spacer(1, 4), fig_image(f, W)]

    for ch, name in (("A", "Channel A — Tech Explainer"), ("B", "Channel B — Graphics Engineer")):
        items = (d.get("trends") or {}).get(ch, [])
        if items:
            rows = [[P("Item", "cellb"), P("Signal", "cellb"), P("What's working", "cellb")]]
            for t in items[:6]:
                rows.append([P(t.get("title"), "cell"), P(t.get("signal"), "cell"), P(t.get("working"), "cell")])
            story += [KeepTogether([P(f"Trends · {name}", "h2"), grid(rows, [70 * mm, 40 * mm, 70 * mm])])]

    research = d.get("research", [])
    if research:
        story += [P("Research tonight", "h2")]
        for r in research:
            pts = "".join(f"<br/>• {esc(p)}" for p in r.get("points", [])[:5])
            box = Table([[Paragraph(f"<b>{esc(r.get('topic'))}</b>: {esc(r.get('headline'))}{pts}", S["body"])]], colWidths=[W])
            box.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), PANEL), ("LEFTPADDING", (0, 0), (-1, -1), 9),
                                     ("RIGHTPADDING", (0, 0), (-1, -1), 9), ("TOPPADDING", (0, 0), (-1, -1), 7),
                                     ("BOTTOMPADDING", (0, 0), (-1, -1), 7), ("ROUNDEDCORNERS", [6, 6, 6, 6])]))
            story += [box, Spacer(1, 5)]

    sched = d.get("schedule", [])
    if sched:
        rows = [[P("Date", "cellb"), P("Phase", "cellb"), P("Night research", "cellb"), P("Your task", "cellb"),
                 P("Content due", "cellb")]]
        for s in sched[:7]:
            rows.append([P(nice_date(s.get("date")), "cell"), P(s.get("phase"), "cell"),
                         P(s.get("research"), "cell"), P(s.get("task"), "cell"), P(s.get("content"), "cell")])
        story += [KeepTogether([P("Next 7 days", "h2"), grid(rows, [27 * mm, 22 * mm, 38 * mm, 58 * mm, 35 * mm])])]

    notes = d.get("notes", [])
    links = d.get("links", {})
    tail = [P(n, "small") for n in notes]
    if links:
        tail.append(Paragraph(" · ".join(f'<link href="{esc(u)}" color="#2F6FDE">{esc(k)}</link>'
                                         for k, u in links.items() if str(u).startswith("https://")), S["small"]))
    if tail:
        story += [Spacer(1, 8)] + tail

    def footer(canvas, doc_):
        canvas.saveState()
        canvas.setFont(FONT, 7.5)
        canvas.setFillColor(MUTED)
        canvas.drawString(15 * mm, 8 * mm, f"Content HQ · Morning Brief {d['date']}")
        canvas.drawRightString(A4[0] - 15 * mm, 8 * mm, f"Page {doc_.page}")
        canvas.restoreState()

    doc.build(story, onFirstPage=footer, onLaterPages=footer)


SAMPLE = {
    "date": "2026-11-30", "title": "Morning Brief — 30 Nov 2026", "status": "Partial", "mode": "Research mode",
    "status_note": "scripts not written", "days_to_launch": 32,
    "kpis": [{"label": "Videos scanned", "value": "227"}],
    "priorities": [{"rank": 1, "task": "…", "why": "…", "due": "2026-12-01", "effort": "5 min", "status": "Open"}],
    "next_actions": ["…"],
    "ideas": [{"id": "261130-01", "channel": "A", "format": "Short", "title": "…", "hook": "…", "score": 8.8, "verdict": "Do now"}],
    "topics": [{"topic": "gta 6 physics", "channel": "B", "score": 61, "change": 3}],
    "trends": {"A": [{"title": "…", "signal": "…", "working": "…"}], "B": []},
    "research": [{"topic": "Astrotalk", "headline": "…", "points": ["…"]}],
    "schedule": [{"date": "2026-12-01", "day": "Tue", "phase": "Research", "research": "…", "task": "…", "content": ""}],
    "notes": ["…"], "links": {"Brief": "https://…", "Dashboard": "https://…"},
}

if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    build(json.load(open(sys.argv[1], encoding="utf-8")), sys.argv[2])
    print("wrote", sys.argv[2])
