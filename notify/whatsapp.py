"""WhatsApp relay through the free CallMeBot API (personal use).

Every 30 minutes the workflow runs this. It reads your Google Calendar's private iCal feed
and forwards each Content HQ reminder to WhatsApp once:
  - "Content HQ — Aaj ka plan" (08:00, written by the Morning Planner): the day's plan,
    brief highlights, scout numbers and links
  - "Content HQ — Evening check" (written by the Evening Reminder)
  - "Shoot: …" / "Upload: …" and other Content HQ events: 60 minutes before they start
What was already sent is remembered in data/notify/sent.json (hashes only, no text).

Secrets (repository settings):
  WHATSAPP_PHONE     your number with country code, e.g. +9198xxxxxxxx
  CALLMEBOT_APIKEY   the key the CallMeBot bot sent you on WhatsApp
  CALENDAR_ICS_URL   optional: your Google Calendar "secret address in iCal format".
                     If set, today's "Content HQ — Aaj ka plan" event (written by the
                     night shift) becomes the message: the day's plan step by step.
Without the first two it prints "skipped" and exits 0. Nothing secret is ever printed.
Links come from scout/config.json -> notify.links. Standard library only.
"""

from __future__ import annotations

import csv
import datetime as dt
import hashlib
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
PLAN_TITLE = "Content HQ — Aaj ka plan"


# ------------------------------------------------------------------ calendar plan
def ics_events(text: str) -> list[dict]:
    """Minimal iCalendar reader: unfolds lines and returns each VEVENT's fields."""
    lines = []
    for raw in text.replace("\r\n", "\n").split("\n"):
        if raw[:1] in (" ", "\t") and lines:
            lines[-1] += raw[1:]
        else:
            lines.append(raw)
    events, cur = [], None
    for line in lines:
        if line == "BEGIN:VEVENT":
            cur = {}
        elif line == "END:VEVENT" and cur is not None:
            events.append(cur)
            cur = None
        elif cur is not None and ":" in line:
            key, val = line.split(":", 1)
            name, _, params = key.partition(";")
            cur[name.upper()] = (val, params)
    return events


def unescape(v: str) -> str:
    return re.sub(r"\\([nN,;\\])", lambda m: "\n" if m.group(1) in "nN" else m.group(1), v)


def event_date_ist(value: str, params: str) -> dt.date | None:
    try:
        if "VALUE=DATE" in params.upper() or len(value) == 8:
            return dt.datetime.strptime(value[:8], "%Y%m%d").date()
        if value.endswith("Z"):
            return dt.datetime.strptime(value, "%Y%m%dT%H%M%SZ").replace(tzinfo=dt.timezone.utc).astimezone(IST).date()
        return dt.datetime.strptime(value[:15], "%Y%m%dT%H%M%S").date()   # TZID=Asia/Kolkata local time
    except ValueError:
        return None


def todays_plan(ics_text: str, today: dt.date) -> str | None:
    for ev in ics_events(ics_text):
        summary = unescape(ev.get("SUMMARY", ("", ""))[0])
        if not summary.startswith(PLAN_TITLE):
            continue
        start = ev.get("DTSTART")
        if start and event_date_ist(*start) == today:
            desc = unescape(ev.get("DESCRIPTION", ("", ""))[0])
            desc = "\n".join(l for l in desc.splitlines() if not l.startswith("content-hq-key"))
            return re.sub(r"<[^>]+>", "", desc).strip()   # Google may add simple HTML
    return None


def event_start(value: str, params: str) -> dt.datetime | None:
    """Start as an aware datetime (all-day events start at 09:00 IST)."""
    try:
        if "VALUE=DATE" in params.upper() or len(value) == 8:
            d = dt.datetime.strptime(value[:8], "%Y%m%d")
            return d.replace(hour=9, tzinfo=IST)
        if value.endswith("Z"):
            return dt.datetime.strptime(value, "%Y%m%dT%H%M%SZ").replace(tzinfo=dt.timezone.utc)
        local = dt.datetime.strptime(value[:15], "%Y%m%dT%H%M%S")
        tz = IST
        m = re.search(r"TZID=([^;:]+)", params)
        if m:
            try:
                from zoneinfo import ZoneInfo
                tz = ZoneInfo(m.group(1))
            except Exception:
                tz = IST
        return local.replace(tzinfo=tz)
    except ValueError:
        return None


def occurrences(ev: dict) -> list[dt.datetime]:
    """Start times of an event; weekly/daily RRULEs with COUNT or UNTIL are expanded (max 60)."""
    start = event_start(*ev["DTSTART"]) if "DTSTART" in ev else None
    if not start:
        return []
    rule = ev.get("RRULE", ("", ""))[0]
    if not rule:
        return [start]
    parts = dict(p.split("=", 1) for p in rule.split(";") if "=" in p)
    step = {"DAILY": 1, "WEEKLY": 7}.get(parts.get("FREQ", ""), 0)
    if not step:
        return [start]
    step *= int(parts.get("INTERVAL", "1") or 1)
    count = int(parts.get("COUNT", "60") or 60)
    until = event_start(parts["UNTIL"], "") if "UNTIL" in parts else None
    out = []
    for k in range(min(count, 60)):
        t = start + dt.timedelta(days=step * k)
        if until and t > until:
            break
        out.append(t)
    return out


def due_messages(ics_text: str, now: dt.datetime, window_h: float = 6) -> list[tuple[str, str]]:
    """(id, text) for each Content HQ reminder whose send time has come in the last window_h hours."""
    out = []
    for ev in ics_events(ics_text):
        if ev.get("STATUS", ("", ""))[0].upper() == "CANCELLED":
            continue
        summary = unescape(ev.get("SUMMARY", ("", ""))[0]).strip()
        desc = unescape(ev.get("DESCRIPTION", ("", ""))[0])
        key = (re.search(r"content-hq-key:\s*(\S+)", desc) or [None, ""])[1]
        if not (summary.startswith("Content HQ") or summary.startswith(("Shoot:", "Upload:")) or key):
            continue
        clean = re.sub(r"<[^>]+>", "", "\n".join(l for l in desc.splitlines() if not l.startswith("content-hq-key"))).strip()
        lead = 0 if key.startswith(("plan|", "evening|", "brief|")) else 60
        for start in occurrences(ev):
            send_at = start - dt.timedelta(minutes=lead)
            if send_at <= now < send_at + dt.timedelta(hours=window_h):
                uid = ev.get("UID", (summary, ""))[0]
                ident = hashlib.sha1(f"{uid}|{start.isoformat()}".encode()).hexdigest()
                local = start.astimezone(IST)
                if key.startswith("plan|"):
                    text = message(plan=clean, today=local.date())
                elif key.startswith(("evening|", "brief|")):
                    text = f"*{summary}*\n{clean}"
                else:
                    text = f"⏰ *{summary}* · {local.strftime('%a')} {local.day} {local.strftime('%b')}, {local.strftime('%H:%M')}\n{clean}"
                out.append((ident, text[:3500]))
    return out


def relay(now: dt.datetime | None = None, state_path: Path | None = None, ics_text: str | None = None) -> int:
    state_path = state_path or ROOT / "data" / "notify" / "sent.json"
    now = now or dt.datetime.now(dt.timezone.utc)
    if ics_text is None:
        url = os.environ.get("CALENDAR_ICS_URL", "").strip()
        if not url:
            print("Relay skipped: add the CALENDAR_ICS_URL repository secret.")
            return 0
        try:
            ics_text = fetch(url)
        except Exception as e:
            print("Calendar read failed:", type(e).__name__)
            return 1
    try:
        sent = json.loads(state_path.read_text(encoding="utf-8")).get("sent", [])
    except Exception:
        sent = []
    todo = [(i, t) for i, t in due_messages(ics_text, now) if i not in sent]
    print(f"Relay: {len(todo)} new reminder(s)")
    failures = 0
    for n, (ident, text) in enumerate(todo):
        if n:
            time.sleep(4)                      # CallMeBot is a shared free service: go gently
        result = send(text)
        if result == 0:
            sent.append(ident)
        elif result == 2:                      # secrets missing: nothing can be sent, try again next run
            break
        else:
            failures += 1
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps({"sent": sent[-500:]}, indent=0) + "\n", encoding="utf-8")
    return 1 if failures else 0


def fetch(url: str) -> str:
    with urllib.request.urlopen(url, timeout=60) as r:
        return r.read().decode("utf-8", "replace")


# ------------------------------------------------------------------ message
def scout_lines(root: Path) -> list[str]:
    out = []
    try:
        meta = json.loads((root / "data" / "latest" / "meta.json").read_text(encoding="utf-8"))
        with (root / "data" / "latest" / "topics.csv").open(encoding="utf-8") as f:
            topics = list(csv.DictReader(f))
        out.append(f"Scout {meta.get('run_date_ist')}: {meta.get('videos')} videos, Gemini watched {meta.get('gemini_analysed')}")
        for ch in ("A", "B"):
            top = sorted((t for t in topics if t.get("target_channel") == ch),
                         key=lambda t: float(t.get("opportunity_score") or 0), reverse=True)[:3]
            if top:
                out.append(f"Top {ch}: " + " · ".join(f"{t['topic']} {t['opportunity_score']}" for t in top))
    except Exception as e:
        out.append(f"(scout data not readable: {type(e).__name__})")
    return out


def message(root: Path = ROOT, plan: str | None = None, today: dt.date | None = None) -> str:
    cfg = json.loads((root / "scout" / "config.json").read_text(encoding="utf-8"))
    links = cfg.get("notify", {}).get("links", {})
    today = today or dt.datetime.now(IST).date()
    head = f"*Content HQ · {today.strftime('%a')} {today.day} {today.strftime('%b')}*"
    if plan:
        lines = [head, "", "*Aaj ka plan*", plan, ""] + scout_lines(root)
    else:
        lines = [head, "Morning Brief ready (aaj ka step-by-step plan nahi mila: calendar event missing)."] + scout_lines(root)
    lines.append("")
    for name, url in links.items():
        if str(url).startswith("https://") and url not in (plan or ""):
            lines.append(f"{name}: {url}")
    return "\n".join(lines)[:3500]


def send(text: str) -> int:
    phone = os.environ.get("WHATSAPP_PHONE", "").strip()
    key = os.environ.get("CALLMEBOT_APIKEY", "").strip()
    if not phone or not key:
        print("WhatsApp skipped: add WHATSAPP_PHONE and CALLMEBOT_APIKEY as repository secrets.")
        return 2
    url = "https://api.callmebot.com/whatsapp.php?" + urllib.parse.urlencode(
        {"phone": phone, "text": text, "apikey": key})
    try:
        body = fetch(url)
    except Exception as e:
        print("WhatsApp send failed:", type(e).__name__)   # never print the URL: it holds the key
        return 1
    ok = "queued" in body.lower() or "sent" in body.lower()
    print("WhatsApp:", "sent" if ok else "unexpected answer from CallMeBot")
    return 0 if ok else 1


def main() -> int:
    if "--relay" in sys.argv:
        return relay()
    plan = None
    ics_url = os.environ.get("CALENDAR_ICS_URL", "").strip()
    if ics_url:
        try:
            plan = todays_plan(fetch(ics_url), dt.datetime.now(IST).date())
            print("Plan from calendar:", "found" if plan else "not found for today")
        except Exception as e:
            print("Calendar read failed:", type(e).__name__)
    text = message(plan=plan)
    if "--dry-run" in sys.argv:
        print(text)
        return 0
    return 0 if send(text) in (0, 2) else 1


if __name__ == "__main__":
    sys.exit(main())
