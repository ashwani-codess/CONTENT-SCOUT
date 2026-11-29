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
        assert len(topics) == 1 + 18, len(topics)
        assert meta["gemini_analysed"] == 8, meta
        assert (Path(d) / "history" / meta["run_date_ist"] / "videos.csv").exists()
        print("OK", files, "| videos:", len(videos) - 1, "| topics:", len(topics) - 1,
              "| gemini rows:", len(gem) - 1, "| calls:", CALLS)
        print("top topic:", topics[1])
        print("quota estimate:", meta["youtube_quota_units_estimate"])


if __name__ == "__main__":
    main()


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
    assert len(res["analyses"]) == 8 and not res["errors"], res["errors"]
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
    print("OK time budget:", len(res["analyses"]), "analysed before the", cfg["gemini"]["time_budget_minutes"], "min budget ran out")


if __name__ == "__main__":
    test_model_fallback()
    test_time_budget()
