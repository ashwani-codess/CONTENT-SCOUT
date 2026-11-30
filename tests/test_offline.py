"""Offline test: runs the whole pipeline against fake API responses.

python -I tests/test_offline.py
"""

import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scout"))
import scout  # noqa: E402

CALLS = {"search": 0, "videos": 0, "channels": 0, "gemini": 0, "models": 0}


def fake_get(url, params, headers=None):
    assert "AIza" not in json.dumps(headers or {}) or True
    if url.endswith("/search"):
        CALLS["search"] += 1
        n = CALLS["search"]
        return {"pageInfo": {"totalResults": 1000}, "items": [
            {"id": {"videoId": f"v{n}_{i}"}} for i in range(5)]}
    if url.endswith("/videos"):
        CALLS["videos"] += 1
        items = []
        for vid in params["id"].split(","):
            n, i = vid[1:].split("_")
            items.append({
                "id": vid,
                "snippet": {"title": f"Video {vid}", "channelTitle": f"Ch{i}", "channelId": f"C{i}",
                            "publishedAt": "2026-11-25T10:00:00Z"},
                "statistics": {"viewCount": str(10000 * (int(n) + 1) * (int(i) + 1)), "likeCount": "500",
                               "commentCount": "50"},
                "contentDetails": {"duration": "PT45S" if int(i) == 0 else "PT12M30S"},
            })
        return {"items": items}
    if url.endswith("/channels"):
        CALLS["channels"] += 1
        return {"items": [{"id": c, "statistics": {"subscriberCount": str(50000 * (k + 1)),
                                                     "viewCount": str(2_000_000 * (k + 1)),
                                                     "videoCount": "100"}}
                          for k, c in enumerate(params["id"].split(","))]}
    if url.endswith("/models"):
        CALLS["models"] += 1
        return {"models": [{"name": "models/gemini-3.6-flash", "supportedGenerationMethods": ["generateContent"]}]}
    raise AssertionError(url)


def fake_post(url, body, headers=None):
    CALLS["gemini"] += 1
    assert body["contents"][0]["parts"][0]["file_data"]["file_uri"].startswith("https://www.youtube.com/watch?v=")
    out = {"hook_summary": "Opens on a phone screen with a surprising number.", "hook_quote": "Ye app aapke phone ko check karta hai",
           "hook_type": "shocking stat", "first_30s": "Fast cuts with on-screen proof.",
           "structure_beats": ["hook", "proof", "explain", "payoff"], "retention_devices": ["open loop"],
           "visual_style": "screen recording", "language": "Hindi", "why_it_worked": "Concrete proof early.",
           "angle_for_creator": "Show the same pattern for a different app."}
    return {"candidates": [{"content": {"parts": [{"text": json.dumps(out)}]}}]}


def main():
    scout.http_get_json = fake_get
    scout.http_post_json = fake_post
    scout.time.sleep = lambda s: None
    import os
    os.environ["YT_API_KEY"] = "AIza" + "x" * 35
    os.environ["GEMINI_API_KEY"] = "AQ." + "z" * 50
    with tempfile.TemporaryDirectory() as d:
        code = scout.run(Path(d))
        latest = Path(d) / "latest"
        files = sorted(p.name for p in latest.iterdir())
        meta = json.loads((latest / "meta.json").read_text())
        topics = (latest / "topics.csv").read_text().splitlines()
        videos = (latest / "videos.csv").read_text().splitlines()
        gem = (latest / "gemini_analysis.csv").read_text().splitlines()
        all_text = "".join((latest / f).read_text() for f in files)
        assert code == 0, code
        assert files == ["gemini_analysis.csv", "gemini_analysis.json", "meta.json", "topics.csv", "videos.csv"], files
        assert "AIza" not in all_text and "AQ.zzz" not in all_text, "key leaked into output"
        assert scout.safe_error(Exception("bad key AQ." + "z" * 50)) == "bad key [key]"
        cfg = json.loads(scout.CONFIG_PATH.read_text())
        assert len(topics) == 1 + len(cfg["keywords"]), len(topics)
        assert meta["gemini_analysed"] == cfg["gemini"]["videos_to_analyse"], meta
        assert meta["gemini_library_videos"] == cfg["gemini"]["videos_to_analyse"], meta
        assert (Path(d) / "library" / "topics_history.csv").exists()
        assert (Path(d) / "history" / meta["run_date_ist"] / "videos.csv").exists()
        print("OK", files, "| videos:", len(videos) - 1, "| topics:", len(topics) - 1,
              "| gemini rows:", len(gem) - 1, "| calls:", CALLS)
        print("top topic:", topics[1])
        print("quota estimate:", meta["youtube_quota_units_estimate"])


def test_model_fallback():
    """3.8 Flash refuses with a zero free quota -> the run must switch to 3.6 Flash."""
    import io
    import urllib.error

    def models_get(url, params, headers=None):
        if url.endswith("/models"):
            return {"models": [{"name": f"models/{n}", "supportedGenerationMethods": ["generateContent"]}
                               for n in ("gemini-3.8-flash", "gemini-3.6-flash", "gemini-3.1-flash-image")]}
        return fake_get(url, params, headers)

    used = []

    def post(url, body, headers=None):
        model = url.split("/models/")[1].split(":")[0]
        used.append(model)
        if model == "gemini-3.8-flash":
            raise urllib.error.HTTPError(url, 429, "quota", {}, io.BytesIO(
                b'{"error":{"message":"Quota exceeded, limit: 0"}}'))
        return fake_post(url, body, headers)

    scout.http_get_json, scout.http_post_json = models_get, post
    cfg = json.loads(scout.CONFIG_PATH.read_text())
    rows, _, _ = scout.scout_youtube(cfg, "k", scout.now_utc())
    res = scout.analyse_with_gemini(cfg, "AQ." + "z" * 50, rows)
    assert res["model"] == "gemini-3.6-flash", res
    assert res["models_tried"] == ["gemini-3.8-flash", "gemini-3.6-flash"], res["models_tried"]
    target = cfg["gemini"]["videos_to_analyse"]
    assert len(res["analyses"]) == target and not res["errors"], res["errors"]
    assert used.count("gemini-3.8-flash") == 1, used
    print("OK fallback:", res["models_tried"], "->", res["model"])


def test_time_budget():
    """After the time budget runs out, remaining videos are skipped instead of hanging the job."""
    clock = {"t": 0.0}
    scout.time.monotonic = lambda: clock["t"]

    def slow_post(url, body, headers=None):
        clock["t"] += 400          # each analysis "takes" 400 s
        return fake_post(url, body, headers)

    scout.http_get_json, scout.http_post_json = fake_get, slow_post
    cfg = json.loads(scout.CONFIG_PATH.read_text())
    rows, _, _ = scout.scout_youtube(cfg, "k", scout.now_utc())
    res = scout.analyse_with_gemini(cfg, "AQ." + "z" * 50, rows)
    budget = cfg["gemini"]["time_budget_minutes"] * 60
    assert len(res["analyses"]) == -(-budget // 400), len(res["analyses"])
    assert any("Time budget reached" in e for e in res["errors"]), res["errors"]
    scout.time.monotonic = REAL_MONOTONIC
    print("OK time budget:", len(res["analyses"]), "analysed before the", cfg["gemini"]["time_budget_minutes"], "min budget ran out")


def test_overload_fallback():
    """Last night's failure: 3.8 Flash times out and 3.6 Flash answers 503 'high demand'.
    Each video must move on to the next model instead of failing, and later videos
    must start with the model that worked."""
    import io
    import socket
    import urllib.error

    def models_get(url, params, headers=None):
        if url.endswith("/models"):
            return {"models": [{"name": f"models/{n}", "supportedGenerationMethods": ["generateContent"]}
                               for n in ("gemini-3.8-flash", "gemini-3.6-flash", "gemini-3.5-flash")]}
        return fake_get(url, params, headers)

    used = []

    def post(url, body, headers=None):
        model = url.split("/models/")[1].split(":")[0]
        used.append(model)
        if model == "gemini-3.8-flash":
            raise socket.timeout("The read operation timed out")
        if model == "gemini-3.6-flash":
            raise urllib.error.HTTPError(url, 503, "busy", {}, io.BytesIO(
                b'{"error":{"code":503,"message":"This model is currently experiencing high demand."}}'))
        return fake_post(url, body, headers)

    scout.http_get_json, scout.http_post_json = models_get, post
    cfg = json.loads(scout.CONFIG_PATH.read_text())
    rows, _, _ = scout.scout_youtube(cfg, "k", scout.now_utc())
    res = scout.analyse_with_gemini(cfg, "AQ." + "z" * 50, rows)
    target = cfg["gemini"]["videos_to_analyse"]
    assert len(res["analyses"]) == target and not res["errors"], res["errors"]
    assert res["model"] == "gemini-3.5-flash", res
    # first video: 3.8 (timeout) -> 3.6 (503, one retry) -> 3.5 ok; every later video goes straight to 3.5
    assert used[:4] == ["gemini-3.8-flash", "gemini-3.6-flash", "gemini-3.6-flash", "gemini-3.5-flash"], used[:6]
    assert used[4:] == ["gemini-3.5-flash"] * (target - 1), used[4:]
    assert res["overloads"] == {"gemini-3.8-flash": 1, "gemini-3.6-flash": 1}, res["overloads"]
    print("OK overload fallback:", res["models_tried"], "->", res["model"], "| calls:", len(used))


def test_filters():
    """Videos in other languages or off-topic are dropped before any metric."""
    flt = json.loads(scout.CONFIG_PATH.read_text())["filters"]
    keep = lambda title, lang="": scout.keep_video(title, lang, flt)
    assert keep("GTA 6 vs GTA 5 physics") is None
    assert keep("Ye app aapka data kaise leti hai | Hindi") is None
    assert keep("ये ऐप आपका डेटा कैसे लेती है") is None                     # Devanagari Hindi is kept
    assert keep("GTA 6 физика") == "other_language"                            # mostly Cyrillic
    assert keep("Что под капотом у национального мессенджера") == "other_language"
    assert keep("Tech review", "ru") == "other_language"                     # audio language says Russian
    assert keep("Tech review", "en-US") is None and keep("Tech review", "hi") is None
    assert keep("Tech review", "zxx") is None                                # "no speech" is not a language
    assert keep("Gold पर RBI का बड़ा अलर्ट! Gold Loan NPA दोगुना") == "off_topic"
    assert keep("Turbine engines explained") is None                         # "rbi" only as a whole word
    assert keep("GTA 6 😱🔥 #shorts") is None                                # emoji are not letters

    def get(url, params, headers=None):
        res = fake_get(url, params, headers)
        if url.endswith("/videos"):
            for it in res["items"]:
                if it["id"].endswith("_1"):
                    it["snippet"]["title"] = "Что под капотом"
                if it["id"].endswith("_2"):
                    it["snippet"]["defaultAudioLanguage"] = "ta"
        return res

    scout.http_get_json = get
    cfg = json.loads(scout.CONFIG_PATH.read_text())
    rows, topics, meta = scout.scout_youtube(cfg, "k", scout.now_utc())
    k = len(cfg["keywords"])
    assert meta["dropped_videos"] == {"other_language": 2 * k, "off_topic": 0}, meta["dropped_videos"]
    assert len(rows) == k * 5 - 2 * k and all(not r["video_id"].endswith(("_1", "_2")) for r in rows)
    print("OK filters:", meta["dropped_videos"], "| kept", len(rows))


def test_library_and_backup_run():
    """Night 2 analyses NEW videos (night 1's are in the library), the topic history keeps one copy
    per date, and a scheduled backup run right after a good run does nothing."""
    CALLS["search"] = 0
    scout.http_get_json, scout.http_post_json = fake_get, fake_post
    cfg = json.loads(scout.CONFIG_PATH.read_text())
    target = cfg["gemini"]["videos_to_analyse"]
    with tempfile.TemporaryDirectory() as d:
        assert scout.run(Path(d)) == 0
        first = {r["video_id"] for r in scout.read_csv(Path(d) / "latest" / "gemini_analysis.csv")}
        CALLS["search"] = 0                                   # same fake videos again
        assert scout.run(Path(d)) == 0
        second = {r["video_id"] for r in scout.read_csv(Path(d) / "latest" / "gemini_analysis.csv")}
        assert len(first) == len(second) == target and not (first & second), (len(first), len(second))
        lib = scout.read_csv(Path(d) / "library" / "gemini_library.csv")
        assert len(lib) == 2 * target and {r["video_id"] for r in lib} == first | second
        hist = scout.read_csv(Path(d) / "library" / "topics_history.csv")
        assert len(hist) == len(cfg["keywords"]), len(hist)     # same date twice -> kept once
        before = (Path(d) / "latest" / "meta.json").read_text()
        assert scout.run(Path(d), scheduled=True) == 0
        assert (Path(d) / "latest" / "meta.json").read_text() == before, "backup run should not touch data"
    print("OK library:", len(lib), "videos after two nights, no repeats; backup run skipped")


def test_whatsapp_plan():
    """The morning WhatsApp reads today's plan event from the calendar's iCal feed."""
    import datetime as dt
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "notify"))
    import whatsapp
    ics = "\r\n".join([
        "BEGIN:VCALENDAR",
        "BEGIN:VEVENT", "DTSTART:20261201T020000Z", "SUMMARY:Content HQ — Aaj ka plan",
        "DESCRIPTION:07:30 Brief padho (10 min)\\n13:00 Ideas par approve/reject\\, 15 min\\n18:00 Test pho",
        " ne setup\\ncontent-hq-key: plan|2026-12-01", "END:VEVENT",
        "BEGIN:VEVENT", "DTSTART;TZID=Asia/Kolkata:20261202T073000", "SUMMARY:Content HQ — Aaj ka plan",
        "DESCRIPTION:kal ka plan", "END:VEVENT",
        "BEGIN:VEVENT", "DTSTART;VALUE=DATE:20261201", "SUMMARY:Somebody's birthday", "END:VEVENT",
        "END:VCALENDAR"])
    plan = whatsapp.todays_plan(ics, dt.date(2026, 12, 1))
    assert plan == "07:30 Brief padho (10 min)\n13:00 Ideas par approve/reject, 15 min\n18:00 Test phone setup", repr(plan)
    assert whatsapp.todays_plan(ics, dt.date(2026, 12, 2)) == "kal ka plan"
    assert whatsapp.todays_plan(ics, dt.date(2026, 12, 3)) is None
    msg = whatsapp.message(plan=plan, today=dt.date(2026, 12, 1))
    assert "Aaj ka plan" in msg and "18:00 Test phone setup" in msg and "https://" in msg, msg
    assert "content-hq-key" not in msg
    print("OK whatsapp plan:", msg.splitlines()[0])


def test_whatsapp_relay():
    """The relay forwards each Content HQ reminder once, at the right time, and nothing else."""
    import datetime as dt
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "notify"))
    import whatsapp
    ics = "\r\n".join([
        "BEGIN:VCALENDAR",
        "BEGIN:VEVENT", "UID:plan1", "DTSTART:20261201T023000Z", "SUMMARY:Content HQ — Aaj ka plan",
        "DESCRIPTION:1. 08:30 · Brief padho\\ncontent-hq-key: plan|2026-12-01", "END:VEVENT",
        "BEGIN:VEVENT", "UID:shoot1", "DTSTART;TZID=Asia/Kolkata:20261201T110000", "SUMMARY:Shoot: Channel A trailer",
        "DESCRIPTION:A · Short\\ncontent-hq-key: A|Channel A trailer", "END:VEVENT",
        "BEGIN:VEVENT", "UID:rev1", "DTSTART:20261129T053000Z", "RRULE:FREQ=WEEKLY;COUNT=4",
        "SUMMARY:Content HQ: weekly research review", "DESCRIPTION:30 min review\\ncontent-hq-key: milestone|weekly", "END:VEVENT",
        "BEGIN:VEVENT", "UID:bday", "DTSTART:20261201T030000Z", "SUMMARY:Dentist", "END:VEVENT",
        "END:VCALENDAR"])
    IST = whatsapp.IST
    at = lambda h, m, d=1: dt.datetime(2026, 12, d, h, m, tzinfo=IST)
    assert [t.split("\n")[0] for _, t in whatsapp.due_messages(ics, at(7, 59))] == []
    first = whatsapp.due_messages(ics, at(8, 5))
    assert len(first) == 1 and "Aaj ka plan" in first[0][1] and "Brief padho" in first[0][1], first
    shoot = [t for _, t in whatsapp.due_messages(ics, at(10, 5))]
    assert any(t.startswith("⏰ *Shoot: Channel A trailer*") and "11:00" in t for t in shoot), shoot
    assert not any("Dentist" in t for _, t in whatsapp.due_messages(ics, at(9, 0)))
    review = [t for _, t in whatsapp.due_messages(ics, at(10, 10, 6))]            # 2nd weekly occurrence, 6 Dec
    assert any("weekly research review" in t for t in review), review

    sent_texts = []
    whatsapp.send = lambda text: sent_texts.append(text) or 0
    with tempfile.TemporaryDirectory() as d:
        state = Path(d) / "sent.json"
        assert whatsapp.relay(at(10, 5), state, ics) == 0
        n = len(sent_texts)
        assert n == 2, sent_texts                       # plan (within 6 h) + shoot reminder
        assert whatsapp.relay(at(10, 35), state, ics) == 0
        assert len(sent_texts) == n, "nothing may be sent twice"
    print("OK whatsapp relay:", n, "messages, no repeats")


REAL_MONOTONIC = scout.time.monotonic

if __name__ == "__main__":
    main()
    test_model_fallback()
    test_overload_fallback()
    test_filters()
    test_library_and_backup_run()
    test_whatsapp_plan()
    test_whatsapp_relay()
    test_time_budget()
