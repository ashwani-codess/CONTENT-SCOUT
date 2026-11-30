# CONTENT-SCOUT

A nightly YouTube trend scout. Runs free on GitHub Actions at **21:47 IST**, with a backup run at **01:17 IST** that only does anything if the main run did not, well before the Claude night shift at 04:08 IST.

| Step | Agent | What it does |
| --- | --- | --- |
| 1 | Data Scout (YouTube Data API) | Finds the last 14 days' top videos for each niche keyword in `scout/config.json`, with real views, likes, comments, duration and channel size |
| 2 | Metrics | Drops videos in other languages or off-topic titles (see `filters` in the config), then views per day, outlier score (video views ÷ the channel's average video), engagement, and an opportunity score per topic |
| 3 | Gemini Video Analyst | Watches the top 24 outlier videos it has not seen before (12 per channel, up to 15 minutes each) and explains the hook, structure, retention tricks and why each one worked. If a model is overloaded or times out, that video moves on to the next model |
| 4 | Output | `data/latest/` (always the newest run), `data/history/YYYY-MM-DD/`, and `data/library/` (every video Gemini has analysed, and each night's topic scores for trend charts) |

Everything here is public YouTube data. API keys live only in GitHub Secrets.

## Setup (one time)

1. **Settings → Secrets and variables → Actions → New repository secret**, add two secrets:
   - `YT_API_KEY` — the YouTube Data API v3 key
   - `GEMINI_API_KEY` — the Gemini API key from AI Studio
2. **Actions** tab → enable workflows if asked → **Nightly content scout** → **Run workflow** for a first test run.
3. After about 5–10 minutes, `data/latest/` appears in the repo.

Keys live only in GitHub Secrets. They are never printed or saved to files.

## Change what it tracks

Edit `scout/config.json`: add or remove keywords (each with `channel` A or B), change the lookback window or how many videos Gemini watches.

## Free limits it stays inside

- YouTube Data API: about 4,950 of the daily 10,000 quota units (49 searches). The backup run skips itself after a good main run, so the two can never pass the limit together.
- Gemini free tier: up to 24 videos and at most 6 hours of video a day (the free tier allows 8), within a 60-minute time budget.
- GitHub Actions: free and unlimited on public repositories.

## Output files

| File | One row per | Key columns |
| --- | --- | --- |
| `videos.csv` | video | views, views_per_day, outlier_x, format, channel_subs, keywords |
| `topics.csv` | keyword | median_views_per_day, small_channel_pct, shorts_pct, opportunity_score |
| `gemini_analysis.csv` / `.json` | analysed video | hook_type, hook_summary, why_it_worked, angle_for_creator |
| `library/gemini_library.csv` | analysed video, all nights | as above + analysed_on |
| `library/topics_history.csv` | keyword per night | run_date + the topics.csv columns |
| `meta.json` | run | run time, quota used, models tried, overloads, dropped videos, errors, metric definitions |

## Test locally

`python -I tests/test_offline.py` runs the whole pipeline against fake API answers.

## WhatsApp relay

`notify/whatsapp.py --relay` runs every 30 minutes (`.github/workflows/morning-whatsapp.yml`). It reads the private iCal feed in the `CALENDAR_ICS_URL` secret and forwards each Content HQ reminder to WhatsApp once through CallMeBot (secrets `WHATSAPP_PHONE`, `CALLMEBOT_APIKEY`). `data/notify/sent.json` keeps hashes of what was sent, never the text.
