# LinkedIn Agent

Automates LinkedIn job search workflows: scrape listings from saved search URLs, score them against your profile with a local LLM (Ollama), and fill Easy Apply forms for review — without auto-submitting applications.

## What it does

1. **Scrape** — Collects job listings from configured LinkedIn search URLs (per country/region).
2. **Score** — Uses Ollama to match each job against your profile and CV text.
3. **Apply** — Opens Easy Apply forms, fills known fields from `profile.json`, uses Ollama for unknown questions, uploads your CV, and stops at the review screen.
4. **Review queue** — Saves filled applications so you can inspect reports and submit manually in LinkedIn.

## Requirements

- Python 3.12+
- [Ollama](https://ollama.com/) running locally
- A LinkedIn account (browser session is persisted)
- macOS recommended (terminal notifications use `osascript`)

## Setup

### 1. Clone and create a virtual environment

```bash
cd linkedin_agent
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
playwright install chromium
```

### 2. Configure environment

```bash
cp .env.example .env
```

Edit `.env` with your LinkedIn saved-search URLs and labels:

```env
JOBS_URLS=["https://www.linkedin.com/jobs/search/?...","https://www.linkedin.com/jobs/search/?..."]
JOBS_URL_LABELS=["US-remote","ES-remote"]
```

`JOBS_URLS` and `JOBS_URL_LABELS` must be JSON arrays on **one line**. Each label maps to the URL at the same index.

### 3. Add your profile and CV

- Edit `data/profile.json` with your contact info, experience, and pre-defined form answers.
- Place your résumé at `data/cv.pdf` (or set `CV_PATH` in `.env`).

### 4. Initialize the database

```bash
python -m src.cli init-db
```

### 5. Log in to LinkedIn

Opens a browser window. Log in manually; the session is saved under `browser_data/`.

```bash
python -m src.cli login
```

### 6. Start Ollama

In a separate terminal:

```bash
ollama serve
ollama pull qwen3:14b   # or whatever you set in OLLAMA_MODEL
```

Verify:

```bash
ollama list
```

## How to run

### Full pipeline (recommended)

Runs scrape → score → apply for **all** countries in `JOBS_URL_LABELS`:

```bash
python -m src.cli run
```

Defaults (configurable in `.env`):

| Step   | Default limit                          |
|--------|----------------------------------------|
| Scrape | All jobs found per URL (`MAX_JOBS_PER_RUN=0`) |
| Score  | 2000 jobs per country                  |
| Apply  | 10 jobs per country                    |

There is a 45-second pause between countries to reduce LinkedIn rate limiting.

### Continue without scraping

If scraping already ran (or LinkedIn blocked further requests), score and apply existing jobs in the database:

```bash
python -m src.cli run --skip-scrape
```

### Run for one country only

Use the 0-based index from `JOBS_URL_LABELS`:

```bash
python -m src.cli run --url-index 0
```

### Skip steps

```bash
python -m src.cli run --skip-scrape          # score + apply only
python -m src.cli run --skip-apply           # scrape + score only
python -m src.cli run --skip-score --skip-apply   # scrape only
```

### Custom limits

```bash
python -m src.cli run --score-limit 500 --apply-limit 5
```

## Individual commands

| Command | Description |
|---------|-------------|
| `python -m src.cli init-db` | Create SQLite database |
| `python -m src.cli login` | Open browser for LinkedIn login |
| `python -m src.cli scrape` | Scrape jobs only |
| `python -m src.cli score` | Score pending jobs with Ollama |
| `python -m src.cli apply` | Fill Easy Apply forms (no submit) |
| `python -m src.cli queue list` | Show review queue |
| `python -m src.cli session summary` | Today's pipeline stats by country |

Examples:

```bash
python -m src.cli scrape --url-index 0
python -m src.cli score --limit 100
python -m src.cli apply --limit 3
python -m src.cli queue list --status ready_for_review
```

## Review workflow

After `apply` or `run`:

1. List queued applications: `python -m src.cli queue list`
2. Open the report path shown for each item (under `logs/reports/`).
3. Open the job in LinkedIn and submit manually from the review screen.

`AUTO_SUBMIT` is always `false` — the agent never clicks Submit.

## Configuration reference

Key variables in `.env`:

| Variable | Description |
|----------|-------------|
| `JOBS_URLS` | LinkedIn search URLs (JSON array, one line) |
| `JOBS_URL_LABELS` | Short labels for each URL (e.g. `US-remote`) |
| `HEADLESS` | `false` to watch the browser (recommended for login/debug) |
| `MAX_JOBS_PER_RUN` | `0` = no cap on jobs scraped per URL |
| `MAX_SCORE_PER_COUNTRY` | Max jobs to score per country per run |
| `MAX_APPLY_PER_RUN` | Max Easy Apply forms to fill per country |
| `MATCH_SCORE_THRESHOLD` | Minimum score (0–100) to qualify for apply |
| `OLLAMA_MODEL` | Model name (must be pulled in Ollama) |
| `SCRAPE_PAUSE_BETWEEN_COUNTRIES_MS` | Delay between country scrapes (default 45000) |
| `PROFILE_PATH` | Path to candidate profile JSON |
| `CV_PATH` | Path to PDF résumé |

See `.env.example` for the full list.

## Troubleshooting

### Ollama not available

```
Ollama is not available or model 'qwen3:14b' is not installed.
```

Start the server and pull the model:

```bash
ollama serve
ollama pull qwen3:14b
```

### LinkedIn HTTP errors / rate limiting

If you see `ERR_HTTP_RESPONSE_CODE_FAILURE` after scraping several countries:

- Wait 30–60 minutes before scraping again.
- Run `python -m src.cli run --skip-scrape` to continue with jobs already in the database.
- Re-login: `python -m src.cli login`
- Increase `SCRAPE_PAUSE_BETWEEN_COUNTRIES_MS` (e.g. `90000`).

Error screenshots are saved to `logs/screenshots/`.

### Session expired

Run `python -m src.cli login` and sign in again in the browser window.

## Tests

```bash
pytest tests/ -q
```

## Project layout

```
src/
  cli.py              # Command-line entry point
  pipeline.py         # Full scrape → score → apply orchestration
  linkedin_scraper.py # Playwright job scraping
  scorer.py           # Ollama job matching
  easy_apply.py       # Easy Apply form filling
  ollama_client.py    # Ollama HTTP client
data/
  profile.json        # Your candidate profile
  cv.pdf              # Your résumé
database/jobs.db      # SQLite (created by init-db)
browser_data/         # Persistent LinkedIn session
logs/                 # Logs, reports, screenshots
```

## Disclaimer

Use responsibly and in line with LinkedIn's Terms of Service. This tool assists with job applications but leaves final submission to you.
