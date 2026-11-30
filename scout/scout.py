"""Content Scout: nightly YouTube Data Scout + Gemini Video Analyst.

Runs on GitHub Actions (free on public repos). Standard library only.

1. Data Scout   - YouTube Data API v3: recent videos per niche keyword, with real
                  views, likes, comments, duration and channel size.
2. Metrics      - views/day, outlier score (views vs the channel's average video),
                  engagement, and a per-topic opportunity score.
3. Gemini       - watches the top outlier videos by URL and explains the hook,
                  structure and why each one worked.
4. Output       - data/latest/*.csv|json (read by the Claude night shift and the
                  dashboard) plus a dated copy in data/history/.

Secrets come from environment variables YT_API_KEY and GEMINI_API_KEY and are
never printed or written to disk.
"""

from __future__ import annotations

import csv
import datetime as dt
import json
import math
import os
import re
import shutil
import socket
import statistics
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "scout" / "config.json"
YT = "https://www.googleapis.com/youtube/v3"
GEMINI = "https://generativelanguage.googleapis.com/v1beta"


# ---------------------------------------------------------------- HTTP layer
# Kept as module-level functions so tests can swap them for fixtures.

def http_get_json(url: str, params: dict, headers: dict | None = None) -> dict:
    full = url + "?" + urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
    req = urllib.request.Request(full, headers=headers or {})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read().decode("utf-8"))


POST_TIMEOUT_S = 150      # set per call by analyse_with_gemini (sized to the video)


def http_post_json(url: str, body: dict, headers: dict | None = None) -> dict:
    data = json.dumps(body).encode("utf-8")
    h = {"Content-Type": "application/json"}
    h.update(headers or {})
    req = urllib.request.Request(url, data=data, headers=h, method="POST")
    with urllib.request.urlopen(req, timeout=POST_TIMEOUT_S) as r:
        return json.loads(r.read().decode("utf-8"))


def is_timeout(e: Exception) -> bool:
    if isinstance(e, (TimeoutError, socket.timeout)):
        return True
    if isinstance(e, urllib.error.URLError) and isinstance(getattr(e, "reason", None), (TimeoutError, socket.timeout)):
        return True
    return "timed out" in str(e).lower()


def safe_error(e: Exception) -> str:
    """Error text with any API key scrubbed out."""
    msg = str(e)
    if isinstance(e, urllib.error.HTTPError):
        try:
            body = e.read().decode("utf-8", "replace")[:400]
        except Exception:
            body = ""
        msg = f"HTTP {e.code}: {body}"
    for secret in (os.environ.get("YT_API_KEY", ""), os.environ.get("GEMINI_API_KEY", "")):
        if secret.strip():
            msg = msg.replace(secret.strip(), "[key]")
    msg = re.sub(r"AIza[0-9A-Za-z_\-]{35}", "[key]", msg)          # classic Google keys
    return re.sub(r"AQ\.[0-9A-Za-z_\-\.]{20,}", "[key]", msg)      # new "AQ." auth keys


# ---------------------------------------------------------------- helpers

def now_utc() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def iso_duration_seconds(d: str) -> int:
    m = re.fullmatch(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", d or "")
    if not m:
        return 0
    days, h, mi, s = (int(x) if x else 0 for x in m.groups())
    return days * 86400 + h * 3600 + mi * 60 + s


def other_script_share(text: str) -> float:
    """Share of the title's letters that are neither Latin nor Devanagari (e.g. Cyrillic, Arabic, Tamil)."""
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return 0.0
    def ok(c: str) -> bool:
        o = ord(c)
        return o < 0x250 or 0x900 <= o <= 0x97F or 0x1E00 <= o <= 0x1EFF
    return sum(1 for c in letters if not ok(c)) / len(letters)


def keep_video(title: str, lang: str, flt: dict) -> str | None:
    """None if the video fits the channels, else the reason it is dropped."""
    allowed = [a.lower() for a in flt.get("allowed_languages", ["hi", "en"])]
    base = (lang or "").split("-")[0].lower()
    if base and base not in ("zxx", "und", "mul") and base not in allowed:
        return "other_language"
    if other_script_share(title) > flt.get("max_other_script_share", 0.3):
        return "other_language"
    for term in flt.get("exclude_title_terms", []):
        if re.search(r"(?<![\w])" + re.escape(term.lower()) + r"(?![\w])", title.lower()):
            return "off_topic"
    return None


def chunks(seq, n):
    for i in range(0, len(seq), n):
        yield seq[i:i + n]


def pct_rank(values: list[float]) -> list[float]:
    """Percentile rank 0..1 for each value (ties share a rank)."""
    if not values:
        return []
    srt = sorted(values)
    n = len(values)
    if n == 1:
        return [1.0]
    return [sum(1 for x in srt if x < v) / (n - 1) for v in values]


# ---------------------------------------------------------------- 1. Data Scout

def scout_youtube(cfg: dict, key: str, now: dt.datetime) -> tuple[list[dict], list[dict], dict]:
    after = (now - dt.timedelta(days=cfg["lookback_days"])).strftime("%Y-%m-%dT%H:%M:%SZ")
    hits: dict[str, dict] = {}          # videoId -> {keywords, channels}
    keyword_meta: list[dict] = []
    errors: list[str] = []
    quota = 0

    for kw in cfg["keywords"]:
        try:
            res = http_get_json(f"{YT}/search", {
                "part": "snippet", "type": "video", "q": kw["q"], "order": "viewCount",
                "publishedAfter": after, "maxResults": cfg["results_per_keyword"],
                "regionCode": kw.get("region"), "relevanceLanguage": kw.get("lang"), "key": key,
            })
            quota += 100
        except Exception as e:  # keep going with other keywords
            errors.append(f"search '{kw['q']}': {safe_error(e)}")
            continue
        ids = [it["id"]["videoId"] for it in res.get("items", []) if it.get("id", {}).get("videoId")]
        keyword_meta.append({"keyword": kw["q"], "channel": kw["channel"], "found": len(ids),
                             "total_results_estimate": res.get("pageInfo", {}).get("totalResults")})
        for vid in ids:
            h = hits.setdefault(vid, {"keywords": [], "channels": set()})
            h["keywords"].append(kw["q"])
            h["channels"].add(kw["channel"])

    # Video details, 50 per call (1 unit each)
    videos: dict[str, dict] = {}
    for batch in chunks(list(hits), 50):
        try:
            res = http_get_json(f"{YT}/videos", {
                "part": "snippet,statistics,contentDetails", "id": ",".join(batch), "key": key})
            quota += 1
        except Exception as e:
            errors.append(f"videos.list: {safe_error(e)}")
            continue
        for it in res.get("items", []):
            videos[it["id"]] = it

    # Channel details, 50 per call
    ch_ids = sorted({v["snippet"]["channelId"] for v in videos.values()})
    channels: dict[str, dict] = {}
    for batch in chunks(ch_ids, 50):
        try:
            res = http_get_json(f"{YT}/channels", {"part": "statistics", "id": ",".join(batch), "key": key})
            quota += 1
        except Exception as e:
            errors.append(f"channels.list: {safe_error(e)}")
            continue
        for it in res.get("items", []):
            channels[it["id"]] = it.get("statistics", {})

    rows = []
    flt = cfg.get("filters", {})
    dropped = {"other_language": [], "off_topic": []}
    for vid, v in videos.items():
        sn, st, cd = v["snippet"], v.get("statistics", {}), v.get("contentDetails", {})
        lang = sn.get("defaultAudioLanguage") or sn.get("defaultLanguage") or ""
        why = keep_video(sn.get("title", ""), lang, flt)
        if why:
            dropped[why].append(vid)
            continue
        cs = channels.get(sn["channelId"], {})
        views = int(st.get("viewCount", 0) or 0)
        likes = int(st.get("likeCount", 0) or 0)
        comments = int(st.get("commentCount", 0) or 0)
        subs = int(cs.get("subscriberCount", 0) or 0) if not cs.get("hiddenSubscriberCount") else 0
        ch_views = int(cs.get("viewCount", 0) or 0)
        ch_count = int(cs.get("videoCount", 0) or 0)
        published = dt.datetime.fromisoformat(sn["publishedAt"].replace("Z", "+00:00"))
        age_days = max((now - published).total_seconds() / 86400, 0.5)
        dur = iso_duration_seconds(cd.get("duration", ""))
        ch_avg = ch_views / ch_count if ch_count else 0
        rows.append({
            "video_id": vid,
            "url": f"https://www.youtube.com/watch?v={vid}",
            "title": sn.get("title", ""),
            "channel_title": sn.get("channelTitle", ""),
            "published": published.strftime("%Y-%m-%d"),
            "target_channel": "/".join(sorted(hits[vid]["channels"])),
            "keywords": "; ".join(hits[vid]["keywords"]),
            "format": "Short" if 0 < dur <= 180 else "Long-form",
            "language": lang,
            "duration_s": dur,
            "views": views,
            "likes": likes,
            "comments": comments,
            "age_days": round(age_days, 1),
            "views_per_day": round(views / age_days),
            "engagement_pct": round(100 * (likes + comments) / views, 2) if views else 0,
            "channel_subs": subs,
            "channel_avg_views": round(ch_avg),
            "outlier_x": round(views / ch_avg, 2) if ch_avg else None,
        })
    rows.sort(key=lambda r: r["views_per_day"], reverse=True)

    topics = build_topics(cfg, rows, keyword_meta)
    meta = {"youtube_quota_units_estimate": quota, "videos": len(rows), "channels": len(channels),
            "lookback_days": cfg["lookback_days"], "errors": errors,
            "dropped_videos": {k: len(v) for k, v in dropped.items()},
            "dropped_video_ids": {k: v[:50] for k, v in dropped.items()}}
    return rows, topics, meta


def build_topics(cfg: dict, rows: list[dict], keyword_meta: list[dict]) -> list[dict]:
    """One row per keyword: demand, competition and an opportunity score (0-100).

    demand            = median views/day of the keyword's top 10 videos
    small_channel_pct = share of those top 10 from channels under 100k subscribers
    opportunity_score = 60% demand percentile (across keywords) + 40% small_channel_pct
    A high score means people are watching this topic now and smaller creators can win.
    """
    out = []
    for km in keyword_meta:
        vids = [r for r in rows if km["keyword"] in r["keywords"].split("; ")]
        top = sorted(vids, key=lambda r: r["views_per_day"], reverse=True)[:10]
        vpd = [r["views_per_day"] for r in top]
        subs = [r["channel_subs"] for r in top if r["channel_subs"]]
        outl = [r["outlier_x"] for r in top if r["outlier_x"] is not None]
        out.append({
            "topic": km["keyword"],
            "target_channel": km["channel"],
            "videos_found": len(vids),
            "median_views_per_day": round(statistics.median(vpd)) if vpd else 0,
            "median_channel_subs": round(statistics.median(subs)) if subs else 0,
            "small_channel_pct": round(100 * sum(1 for r in top if 0 < r["channel_subs"] < 100_000) / len(top)) if top else 0,
            "best_outlier_x": max(outl) if outl else None,
            "shorts_pct": round(100 * sum(1 for r in top if r["format"] == "Short") / len(top)) if top else 0,
        })
    ranks = pct_rank([math.log10(t["median_views_per_day"] + 1) for t in out])
    for t, pr in zip(out, ranks):
        t["opportunity_score"] = round(60 * pr + 0.4 * t["small_channel_pct"])
    out.sort(key=lambda t: t["opportunity_score"], reverse=True)
    return out


# ---------------------------------------------------------------- 2. Gemini Analyst

PROMPT = """You are a YouTube strategist analysing one video for a creator.
Creator's channel {letter}: {about}

Watch the whole video (audio and visuals) and return ONLY a JSON object with these keys:
"hook_summary": what happens in the first 3 seconds, in your own words (max 30 words),
"hook_quote": the opening spoken line, at most 12 words, or "" if none,
"hook_type": one of "question", "shocking stat", "bold claim", "visual demo", "story", "contrarian", "other",
"first_30s": how the first 30 seconds keep viewers watching (max 40 words),
"structure_beats": list of 3-7 short beats describing the video's structure in order,
"retention_devices": list of techniques that keep viewers watching (open loops, pattern interrupts, on-screen proof, pacing, etc.),
"visual_style": talking head / screen recording / gameplay / animation / mixed, with one detail,
"language": spoken language(s),
"why_it_worked": 2-3 sentences, specific to this video,
"angle_for_creator": one original video idea for the creator's channel inspired by this video's pattern (not a copy), max 30 words.
Describe, do not transcribe. Never reproduce more than 12 consecutive words from the video."""


def candidate_models(key: str, preferred: list[str]) -> list[str]:
    """Preferred models this key can use, in order, plus any other plain Flash model as a last resort."""
    try:
        res = http_get_json(f"{GEMINI}/models", {"pageSize": 1000}, headers={"x-goog-api-key": key})
    except Exception as e:
        print("Gemini model list failed:", safe_error(e))
        return list(preferred)
    names = {m["name"].split("/", 1)[-1] for m in res.get("models", [])
             if "generateContent" in m.get("supportedGenerationMethods", [])}
    ordered = [p for p in preferred if p in names]
    bad = ("image", "tts", "live", "embed", "audio", "pro", "omni", "transcribe", "robotics", "computer")
    extra = sorted((n for n in names if "flash" in n and n not in ordered and not any(b in n for b in bad)),
                   reverse=True)
    return ordered + extra


def choose_videos(cfg: dict, rows: list[dict], skip_ids: set | frozenset = frozenset()) -> list[dict]:
    """Top outliers to analyse tonight, spread across channels and keywords.
    Videos analysed on an earlier night (skip_ids) are left out, so each night adds new ones."""
    g = cfg["gemini"]
    pool = [r for r in rows if r["views"] >= g["min_views"] and r["outlier_x"] is not None
            and 0 < r["duration_s"] <= g["max_video_minutes"] * 60 and r["video_id"] not in skip_ids]
    pool.sort(key=lambda r: (r["outlier_x"], r["views_per_day"]), reverse=True)
    picked, per_ch, per_kw, seconds = [], {}, {}, 0
    budget = g["daily_video_hours_budget"] * 3600
    for r in pool:
        ch = r["target_channel"].split("/")[0]
        kw = r["keywords"].split("; ")[0]
        if per_ch.get(ch, 0) >= g["max_per_channel"] or per_kw.get(kw, 0) >= g["max_per_keyword"]:
            continue
        if seconds + r["duration_s"] > budget:
            continue
        picked.append(r)
        per_ch[ch] = per_ch.get(ch, 0) + 1
        per_kw[kw] = per_kw.get(kw, 0) + 1
        seconds += r["duration_s"]
        if len(picked) >= g["videos_to_analyse"]:
            break
    return picked


def analyse_with_gemini(cfg: dict, key: str, rows: list[dict], skip_ids: set | frozenset = frozenset()) -> dict:
    """Analyse the chosen videos.

    Two kinds of model problem are handled differently from a problem with the video:
    - refused  (403/404, or a free quota of 0): the model is dropped for the whole run;
    - overloaded (timeout, 500/502/503/504 "high demand", or 429): after one short retry,
      that video moves on to the next model, and the overloaded model goes to the back.
    The model that last worked is tried first for the next video.
    """
    global POST_TIMEOUT_S
    g = cfg["gemini"]
    models = candidate_models(key, g["preferred_models"])
    result = {"model": None, "models_tried": [], "analyses": [], "errors": [], "overloads": {}}
    if not models:
        result["errors"].append("No suitable Gemini model found for this key.")
        return result
    picked = choose_videos(cfg, rows, skip_ids)
    deadline = time.monotonic() + g.get("time_budget_minutes", 24) * 60
    max_models = g.get("max_models_per_video", 3)
    max_timeout = g.get("request_timeout_max_seconds", 240)
    for i, r in enumerate(picked):
        left = deadline - time.monotonic()
        if left < 60 or not models:
            why = "Time budget reached" if models else "No Gemini model left"
            result["errors"].append(f"{why}; skipped {len(picked) - i} video(s).")
            print(f"Gemini: {why.lower()}, skipping {len(picked) - i} video(s)", flush=True)
            break
        print(f"Gemini {i + 1}/{len(picked)}: {r['video_id']} ({r['duration_s']} s)", flush=True)
        letter = r["target_channel"].split("/")[0]
        about = cfg["channels"][letter]["about"]
        body = {
            "contents": [{"parts": [
                {"file_data": {"file_uri": r["url"]}},
                {"text": PROMPT.format(letter=letter, about=about)},
            ]}],
            "generationConfig": {"responseMimeType": "application/json", "temperature": 0.4,
                                 "mediaResolution": "MEDIA_RESOLUTION_LOW"},
        }
        if i:
            time.sleep(g["seconds_between_calls"])
        data, errs, tried = None, [], 0
        while data is None and models and tried < max_models:
            left = deadline - time.monotonic()
            if left < 60:
                errs.append("time budget reached")
                break
            model = models[0]
            tried += 1
            if model not in result["models_tried"]:
                result["models_tried"].append(model)
            POST_TIMEOUT_S = max(30, min(max_timeout, 90 + 0.15 * r["duration_s"], left - 10))
            problem = None                      # None | "refused" | "overloaded" | "video"
            for attempt in range(2):
                try:
                    resp = http_post_json(f"{GEMINI}/models/{model}:generateContent", body,
                                          headers={"x-goog-api-key": key})
                    text = resp["candidates"][0]["content"]["parts"][0]["text"]
                    data = json.loads(text)
                    problem = None
                    break
                except urllib.error.HTTPError as e:
                    msg = safe_error(e)
                    errs.append(f"{model}: {msg[:160]}")
                    if e.code in (403, 404) or (e.code == 429 and "limit: 0" in msg):
                        problem = "refused"
                        break
                    if e.code in (429, 500, 502, 503, 504):
                        problem = "overloaded"
                        if attempt == 0 and deadline - time.monotonic() > 120:
                            time.sleep(15)      # one short retry on the same model
                            continue
                        break
                    problem = "video"           # 400 etc.: this video can't be read
                    break
                except Exception as e:
                    errs.append(f"{model}: {safe_error(e)[:160]}")
                    problem = "overloaded" if is_timeout(e) else "video"
                    break
            if data is not None:
                result["model"] = model
                break
            if problem == "refused":
                models.pop(0)
                print(f"  {model} refused; dropped for this run", flush=True)
            elif problem == "overloaded":
                result["overloads"][model] = result["overloads"].get(model, 0) + 1
                if len(models) > 1:
                    models.append(models.pop(0))     # next model gets this video now
                    print(f"  {model} overloaded; trying {models[0]}", flush=True)
            else:
                break                                # the video's problem, not the model's
        if data is None:
            err = " | ".join(errs) or "no model available"
            result["errors"].append(f"{r['video_id']}: {err}")
            print("  failed:", err[:300], flush=True)
            continue
        print("  ok via", result["model"], flush=True)
        data.update({k: r[k] for k in ("video_id", "url", "title", "channel_title", "target_channel",
                                       "format", "views", "views_per_day", "outlier_x", "published")})
        data["model"] = result["model"]
        result["analyses"].append(data)
    return result


# ---------------------------------------------------------------- 3. Output

def write_csv(path: Path, rows: list[dict]):
    path.parent.mkdir(parents=True, exist_ok=True)
    if not rows:
        path.write_text("", encoding="utf-8")
        return
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)


def flat_analyses(analyses: list[dict]) -> list[dict]:
    """CSV-friendly version of the Gemini analyses for the dashboard."""
    out = []
    for a in analyses:
        out.append({
            "video_id": a.get("video_id"), "url": a.get("url"), "title": a.get("title"),
            "channel_title": a.get("channel_title"), "target_channel": a.get("target_channel"),
            "format": a.get("format"), "views": a.get("views"), "views_per_day": a.get("views_per_day"),
            "outlier_x": a.get("outlier_x"), "hook_type": a.get("hook_type"),
            "hook_summary": a.get("hook_summary"), "why_it_worked": a.get("why_it_worked"),
            "angle_for_creator": a.get("angle_for_creator"),
        })
    return out


def read_csv(path: Path) -> list[dict]:
    if not path.exists() or not path.stat().st_size:
        return []
    with path.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def update_library(lib: Path, run_date: str, topics: list[dict], analyses: list[dict]) -> dict:
    """Keep what December's research adds up to, not just tonight's run.

    gemini_library.csv  every video Gemini has analysed, newest first, one row per video
    topics_history.csv  each night's topic scores, so trends over time can be charted
    """
    old = read_csv(lib / "gemini_library.csv")
    new = [dict(a, analysed_on=run_date) for a in flat_analyses(analyses)]
    seen = {r["video_id"] for r in new}
    library = new + [r for r in old if r.get("video_id") not in seen]
    hist = [r for r in read_csv(lib / "topics_history.csv") if r.get("run_date") != run_date]
    hist += [dict({"run_date": run_date}, **t) for t in topics]
    hist.sort(key=lambda r: (r["run_date"], r["topic"]))
    write_csv(lib / "gemini_library.csv", library)
    write_csv(lib / "topics_history.csv", hist)
    return {"gemini_library_videos": len(library), "topic_history_days": len({r["run_date"] for r in hist})}


def fresh_run_exists(out_dir: Path, hours: float) -> bool:
    """True when data/latest already holds a good run from the last `hours` hours (used by the backup schedule)."""
    try:
        meta = json.loads((out_dir / "latest" / "meta.json").read_text(encoding="utf-8"))
        ran = dt.datetime.strptime(meta["run_at_utc"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)
    except Exception:
        return False
    return meta.get("videos", 0) > 0 and (now_utc() - ran).total_seconds() < hours * 3600


def run(out_dir: Path | None = None, scheduled: bool = False) -> int:
    cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    yt_key = os.environ.get("YT_API_KEY", "").strip()
    gm_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not yt_key:
        print("YT_API_KEY is not set. Add it under repo Settings -> Secrets and variables -> Actions.")
        return 1
    now = now_utc()
    out_dir = out_dir or ROOT / "data"
    latest = out_dir / "latest"
    lib = out_dir / "library"
    if scheduled and fresh_run_exists(out_dir, cfg.get("skip_if_fresh_hours", 10)):
        print("A good run already happened in the last", cfg.get("skip_if_fresh_hours", 10), "hours; skipping this backup run.")
        return 0

    rows, topics, meta = scout_youtube(cfg, yt_key, now)
    print(f"Scout: {len(rows)} videos, {len(topics)} topics, ~{meta['youtube_quota_units_estimate']} quota units", flush=True)
    for err in meta["errors"]:
        print("  scout error:", err[:200], flush=True)
    # Save the YouTube numbers first, so a slow or failed Gemini step never loses them.
    if latest.exists():
        shutil.rmtree(latest)
    write_csv(latest / "videos.csv", rows)
    write_csv(latest / "topics.csv", topics)

    gem = {"model": None, "analyses": [], "errors": ["GEMINI_API_KEY not set; skipped."]}
    if gm_key and rows:
        done = set()
        if cfg["gemini"].get("skip_already_analysed", True):
            done = {r.get("video_id") for r in read_csv(lib / "gemini_library.csv")}
        gem = analyse_with_gemini(cfg, gm_key, rows, done)
        print(f"Gemini ({gem['model']}): {len(gem['analyses'])} videos analysed, {len(gem['errors'])} errors", flush=True)

    meta.update({
        "run_at_utc": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "run_date_ist": (now + dt.timedelta(hours=5, minutes=30)).strftime("%Y-%m-%d"),
        "gemini_model": gem["model"], "gemini_analysed": len(gem["analyses"]),
        "gemini_models_tried": gem.get("models_tried", []), "gemini_overloads": gem.get("overloads", {}),
        "gemini_errors": gem["errors"],
        "method": {
            "views_per_day": "views / days since upload (min 0.5 day)",
            "outlier_x": "video views / channel's lifetime average views per video",
            "opportunity_score": "60% x demand percentile (median views/day of a topic's top 10) + 0.4 x % of those top 10 from channels under 100k subs",
            "format": "Short if duration <= 180 s, else Long-form",
            "library": "data/library keeps every analysed video (a video is analysed once, ever) and each night's topic scores",
            "filters": "videos whose audio language is not Hindi/English, whose title is mostly in another script, or whose title has an excluded term are dropped before any metric",
        },
    })

    meta.update(update_library(lib, meta["run_date_ist"], topics, gem["analyses"]))
    write_csv(latest / "gemini_analysis.csv", flat_analyses(gem["analyses"]))
    (latest / "gemini_analysis.json").write_text(json.dumps(gem, ensure_ascii=False, indent=2), encoding="utf-8")
    (latest / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    hist = out_dir / "history" / meta["run_date_ist"]
    if hist.exists():
        shutil.rmtree(hist)
    shutil.copytree(latest, hist)
    print("Wrote", latest)
    return 0 if rows else 2


if __name__ == "__main__":
    sys.exit(run(scheduled="--scheduled" in sys.argv))
