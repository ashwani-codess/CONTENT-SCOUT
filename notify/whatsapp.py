"""Send the morning WhatsApp message through the free CallMeBot API (personal use).

Needs two repository secrets: WHATSAPP_PHONE (with country code, e.g. +9198xxxxxxxx)
and CALLMEBOT_APIKEY (the key the CallMeBot bot sends you on WhatsApp). Without
them it prints "skipped" and exits 0, so the workflow never fails because of it.
Links come from scout/config.json -> notify.links. Standard library only.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def message(root: Path = ROOT) -> str:
    cfg = json.loads((root / "scout" / "config.json").read_text(encoding="utf-8"))
    links = cfg.get("notify", {}).get("links", {})
    lines = ["*Content HQ: Morning Brief ready*"]
    try:
        meta = json.loads((root / "data" / "latest" / "meta.json").read_text(encoding="utf-8"))
        import csv
        with (root / "data" / "latest" / "topics.csv").open(encoding="utf-8") as f:
            topics = list(csv.DictReader(f))
        with (root / "data" / "latest" / "videos.csv").open(encoding="utf-8") as f:
            videos = list(csv.DictReader(f))
        lines.append(f"Scout {meta.get('run_date_ist')}: {meta.get('videos')} videos, Gemini watched {meta.get('gemini_analysed')}")
        for ch in ("A", "B"):
            top = sorted((t for t in topics if t.get("target_channel") == ch),
                         key=lambda t: float(t.get("opportunity_score") or 0), reverse=True)[:3]
            if top:
                lines.append(f"Top {ch}: " + " · ".join(f"{t['topic']} {t['opportunity_score']}" for t in top))
        best = max((v for v in videos if v.get("outlier_x")), key=lambda v: float(v["outlier_x"]), default=None)
        if best:
            lines.append(f"Biggest outlier: {best['title'][:70]} ({float(best['outlier_x']):.0f}x)")
    except Exception as e:  # data missing: still send the links
        lines.append(f"(scout data not readable: {type(e).__name__})")
    for name, url in links.items():
        if str(url).startswith("https://"):
            lines.append(f"{name}: {url}")
    return "\n".join(lines)


def send(text: str) -> int:
    phone = os.environ.get("WHATSAPP_PHONE", "").strip()
    key = os.environ.get("CALLMEBOT_APIKEY", "").strip()
    if not phone or not key:
        print("WhatsApp skipped: add WHATSAPP_PHONE and CALLMEBOT_APIKEY as repository secrets.")
        return 0
    url = "https://api.callmebot.com/whatsapp.php?" + urllib.parse.urlencode(
        {"phone": phone, "text": text, "apikey": key})
    try:
        with urllib.request.urlopen(url, timeout=60) as r:
            body = r.read().decode("utf-8", "replace")
    except Exception as e:
        print("WhatsApp send failed:", type(e).__name__)   # never print the URL: it holds the key
        return 1
    ok = "queued" in body.lower() or "sent" in body.lower()
    print("WhatsApp:", "sent" if ok else "unexpected answer")
    return 0 if ok else 1


if __name__ == "__main__":
    text = message()
    if "--dry-run" in sys.argv:
        print(text)
        sys.exit(0)
    sys.exit(send(text))
