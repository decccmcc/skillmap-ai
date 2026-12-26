# Skillmap AI — Project Context

CV vs Job Description gap analysis web app.

## Tech Stack

- Python 3.12, Django 6
- SQLite for local dev; Postgres supported via `DATABASE_URL` (`dj-database-url`)
- Groq client (`groq`) for main analysis LLM calls
- Google GenAI / Gemini client libraries (optional experiments only)
- Hand-written CSS + self-hosted fonts (no CSS framework); vanilla JS in `static/js/script.js`

## Key Environment Variables

- `GROQ_API_KEY` — required for the main analysis flow
- `GEMINI_API_KEY` — optional (test scripts only)
- `DATABASE_URL` — optional (overrides SQLite)
- `SECRET_KEY`, `DEBUG` — standard Django settings

## Important Files

| File | Purpose |
|------|---------|
| `core/settings.py` | Django settings: DB config, logging, LOGIN_* settings |
| `core/urls.py` | Mounts admin, auth (`accounts/`), and `analyzer.urls` |
| `core/runner.py` | `TEST_RUNNER`: swaps manifest static storage for plain storage and quiets `analyzer.helpers`, so `manage.py test` runs with no `collectstatic` step |
| `analyzer/models.py` | `GapAnalysis` model — fields: `user` FK, `cv_text`, `jd_text`, `job_title`, `status`, `result` (JSON), `match_score`, `created_at` |
| `analyzer/views.py` | `analyze` (paste or upload → validate → rate limit → Groq → cache under a token kept in the session), `analyze_results`, `save_analysis` (POST token only; copies from cache), `results`, `delete_analysis` (POST only; owner-filtered), `history` |
| `analyzer/uploads.py` | `extract_text_from_upload`: PDF (`pypdf`), DOCX (`python-docx`), TXT → text; raises `UploadError` with user-safe messages; 4 MB / 10-page / zip-size limits |
| `analyzer/ratelimit.py` | `check_and_consume`: fixed-window limits in the DB cache, per user or per IP; `client_ip` trusts `X-Real-IP` only when `RATELIMIT_TRUST_PROXY_HEADER` |
| `analyzer/scoring.py` | `compute_match_score`: 0-100 score from the model's classified `matches`/`gaps` (`importance` weight x coverage credit); tolerant of malformed output; `None` when nothing to score |
| `analyzer/helpers.py` | Extraction and JSON parsing helpers: `extract_cv_summary`, `extract_jd_summary`, `parse_json_response` |
| `analyzer/templates/` | `base.html`, `analyze.html`, `results.html`, `registration/login.html` |
| `analyzer/migrations/` | Includes migration adding `user` FK |
| `check_extraction_logging.py` | Local script to exercise extractors |
| `check_gemini.py` | Local Gemini connectivity/check script |
| `.github/workflows/ci.yml` | CI: `manage.py check`, missing-migration check, test suite (needs only `SECRET_KEY`) |
| `README.md`, `LICENSE`, `.env.example` | Public docs (MIT); `.env.example` lists every env var the settings read |

## Auth & Data Ownership

- Django built-in auth (`django.contrib.auth`) with a `user` FK on `GapAnalysis`.
- Views are protected with `@login_required`; `results` filters by `user=request.user` to prevent ID scraping.
- Unsaved results: ownership is the token list in `request.session['analysis_tokens']` (survives login's session-key rotation). Never trust result data posted from the browser; save reads from the cache.
- Rate limits: `ANALYSIS_RATE_LIMITS` in settings; only requests that would call the model are counted.
- Login URLs mounted at `/accounts/login/` via `django.contrib.auth.urls`.

## Development Commands

```bash
# Set up environment
python -m venv .venv
source .venv/Scripts/activate   # Windows
pip install -r requirements.txt

# Run
python manage.py migrate
python manage.py runserver

# Utilities
python manage.py createsuperuser
python manage.py test
python check_extraction_logging.py
python check_gemini.py
```

## Conventions

- Extraction helpers (`extract_cv_summary`, `extract_jd_summary`) trim inputs before model calls to reduce token usage — reuse them in any new analysis pipelines.
- `parse_json_response` is robust to code fences; use it for all LLM response parsing.
- Model-call failures return a code from `ERROR_MESSAGES` in `analyzer/views.py`; never put exception text in `result` (it is shown on the page). Log the detail to `analyzer.views` instead.
- Never ask the model for the match score: it classifies each skill and `compute_match_score` calculates the number. `_run_analysis` overwrites any score the model returns.
- Logging for extraction is configured in `core/settings.py` under logger name `analyzer.helpers`.

## Where to Look for Common Tasks

- New views or API endpoints → `analyzer/views.py` + `analyzer/urls.py`
- Data model changes → `analyzer/models.py` + new migration in `analyzer/migrations/`
- Prompt or model changes → `analyzer/views.py` (`PROMPT` constant)

## Security

- Never commit `GROQ_API_KEY`, `GEMINI_API_KEY`, or `SECRET_KEY` — use `.env` locally or platform secrets in production.
- Always include `user=request.user` filters on `GapAnalysis` queries; recommend `@login_required` on all views that create or query analyses.
- Per-user isolation is enforced at the app level; Postgres Row-Level Security is a future option for stricter enforcement.

## Guidance

- Prefer minimal, focused edits that preserve existing behavior unless a redesign is explicitly requested.
- `GapAnalysis.user` exists on every record — most queries should respect ownership checks.
- When adding features that change the files listed above, update this file with new entry points, migrations, and env requirements.
