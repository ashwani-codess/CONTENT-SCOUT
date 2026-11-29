# CONTENT-SCOUT

A nightly YouTube trend scout. Runs free on GitHub Actions at **02:00 IST**, two hours before the Claude night shift.

| Step | Agent | What it does |
| --- | --- | --- |
| 1 | Data Scout (YouTube Data API) | Finds the last 14 days' top videos for each niche keyword in `scout/config.json`, with real views, likes, comments, duration and channel size |
| 2 | Metrics | Views per day, outlier score (video views ÷ the channel's average video), engagement, and an opportunity score per topic |
| 3 | Gemini Video Analyst | Watches the top 8 outlier videos (4 per channel) and explains the hook, structure, retention tricks and why each one worked |
| 4 | Output | `data/latest/` (always the newest run) and `data/history/YYYY-MM-DD/` |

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

- YouTube Data API: about 1,800 of the daily 10,000 quota units (18 searches).
- Gemini free tier: up to 8 videos and at most 7 hours of video a day (the free tier allows 8).
- GitHub Actions: free and unlimited on public repositories.

## Output files

| File | One row per | Key columns |
| --- | --- | --- |
| `videos.csv` | video | views, views_per_day, outlier_x, format, channel_subs, keywords |
| `topics.csv` | keyword | median_views_per_day, small_channel_pct, shorts_pct, opportunity_score |
| `gemini_analysis.csv` / `.json` | analysed video | hook_type, hook_summary, why_it_worked, angle_for_creator |
| `meta.json` | run | run time, quota used, model, errors, metric definitions |

## Test locally

`python -I tests/test_offline.py` runs the whole pipeline against fake API answers.
