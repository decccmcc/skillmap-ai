# Skillmap AI

[![CI](https://github.com/decccmcc/skillmap-ai/actions/workflows/ci.yml/badge.svg)](https://github.com/decccmcc/skillmap-ai/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.12-3776AB?logo=python&logoColor=white)
![Django](https://img.shields.io/badge/django-6.0-092E20?logo=django&logoColor=white)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

**Paste or upload a CV, add a job description. Get a match score, the skill gaps that matter, and a route to close each one.**

Skillmap AI is a Django web app that compares a CV against a job description with a large language model. Instead of keyword counting, it checks each requirement against the evidence in the CV. It returns a structured report: an overall score, gaps graded by severity with a learning pathway for each, and the matches it found, with the evidence behind them.

**[Live demo →](https://skillmap-ai-one.vercel.app/)**

<p align="center">
  <img src="docs/screenshots/analyze.png" alt="New analysis form with a CV and job description pasted in" width="49%">
  <img src="docs/screenshots/results.png" alt="Gap analysis report showing a match score of 70 and the first two skill gaps" width="49%">
</p>
<p align="center">
  <img src="docs/screenshots/history.png" alt="History page listing three saved reports with their scores" width="70%">
</p>
<p align="center"><sub>All screenshots use fictional sample CVs and job descriptions.</sub></p>

---

## Contents

- [Features](#features)
- [How it works](#how-it-works)
- [Tech stack](#tech-stack)
- [Getting started](#getting-started)
- [Running the tests](#running-the-tests)
- [Deployment](#deployment)
- [Design decisions](#design-decisions)
- [Project structure](#project-structure)
- [Roadmap](#roadmap)
- [License](#license)

## Features

- **Upload or paste your CV.** PDF, Word (.docx) and .txt files are supported
- **Match score (0–100)** with a band label (strong, good, partial, weak)
- **Gaps graded by severity** (critical, moderate, minor). Each one shows what the job description asks for, what the CV shows, and a learning pathway with a rough timescale
- **Evidence-backed matches** that say *how* the CV demonstrates each skill, graded as strong or partial
- **Accounts and history.** Sign up, save reports, come back to them later, and delete them permanently
- **Per-user data isolation.** Users can only ever see their own reports
- **Rate limited.** Each analysis is a paid model call, so requests are capped per account and per IP
- **Try before signing up.** Anyone can run an analysis. Logging in is only needed to save it
- **Input trimming.** CVs and job descriptions are cut down to their relevant sections before the model call, which reduces token use
- **Accessible UI.** Hand-written CSS with self-hosted fonts, no CDN, a skip link, and live character counters

## How it works

```mermaid
flowchart LR
    A[User pastes or uploads CV + JD] --> U[Extract text from file<br/>PDF / DOCX / TXT]
    U --> B[Validate input<br/>≤ 20,000 chars each]
    B --> R[Rate limit<br/>per user / per IP]
    R --> C[Extract relevant sections<br/>helpers.py]
    C --> D[Groq LLM<br/>classifies each skill]
    D --> E[Parse JSON<br/>fence-tolerant]
    E --> S[Compute score<br/>scoring.py]
    S --> F[(Cache<br/>1-hour expiry)]
    F --> G[Results page]
    G -->|Logged in + Save| H[(GapAnalysis<br/>owned by user)]
    H --> I[History]
```

1. The form posts the CV (pasted text or an uploaded file), the job description and an optional job title. An uploaded file is converted to text and replaces any pasted text.
2. The request is checked against the rate limit. Only requests that would reach the model are counted.
3. `extract_cv_summary` and `extract_jd_summary` keep the skills, experience, education, requirements and responsibilities, and drop boilerplate such as culture blurbs and application instructions.
4. The trimmed text goes to a Groq-hosted model with a prompt that asks for a fixed JSON shape.
5. `parse_json_response` strips code fences and pulls out the JSON object, even when the model wraps it in prose. `compute_match_score` then calculates the score from the model's per-skill classifications.
6. The result is held in the cache under a random token, tied to the browser session that created it, and shown on the results page.
7. A logged-in user can save the report. The save posts only the token, and the server copies the cached result into a `GapAnalysis` row, so the stored report is exactly what the model returned and is linked to their account.

## Tech stack

| Layer | Choice |
|---|---|
| Language | Python 3.12 |
| Framework | Django 6 |
| Auth | django-allauth (username + password) |
| LLM | Groq API |
| Database | SQLite locally, PostgreSQL in production (via `dj-database-url`) |
| Cache | Django database cache (temporary unsaved results) |
| Static files | WhiteNoise with compressed, hashed assets |
| File parsing | `pypdf` (PDF), `python-docx` (Word) |
| Frontend | Django templates, hand-written CSS, a small vanilla JS file |
| Hosting | Vercel (serverless) or any WSGI host via Gunicorn (`Procfile`) |
| CI | GitHub Actions |

## Getting started

### Prerequisites

- Python 3.12
- A free [Groq API key](https://console.groq.com/keys)

### Setup

```bash
git clone https://github.com/decccmcc/skillmap-ai.git
cd skillmap-ai

python -m venv .venv
source .venv/Scripts/activate      # Windows (Git Bash)
# .venv\Scripts\Activate.ps1       # Windows (PowerShell)
# source .venv/bin/activate        # macOS / Linux

pip install -r requirements.txt
```

Copy the example environment file and fill it in:

```bash
cp .env.example .env
```

| Variable | Required | Description |
|---|---|---|
| `SECRET_KEY` | Yes | Django secret key. Generate one with `python -c "from django.core.management.utils import get_random_secret_key as k; print(k())"` |
| `GROQ_API_KEY` | Yes | Key for the analysis model |
| `DEBUG` | No | `True` for local development. Leave it unset in production |
| `DATABASE_URL` | No | A Postgres URL. Leave it unset to use local SQLite |

Then run:

```bash
python manage.py migrate
python manage.py createsuperuser   # optional, for /admin/
python manage.py runserver
```

Open <http://127.0.0.1:8000/>.

## Running the tests

```bash
python manage.py test
```

The tests use a fake Groq client, so they never call the real API and don't need an API key. They cover:

- the analyze → cache → results flow, including refreshing the results page without calling the model again
- results being private to the browser session that created them
- malformed and oversized input, a score added by the model being ignored, and a missing API key
- model failures (timeouts, rate limits, outages, context-length errors, unexpected exceptions) each showing a friendly message and never the raw error text
- the score formula: weighting, partial credit, duplicate skills, unexpected labels and malformed output
- CV uploads: PDF, DOCX (including tables) and TXT, plus unsupported, corrupt, empty and oversized files
- saving: only the token is trusted, forged fields are ignored, other sessions' tokens are rejected, failed reports can't be saved, a double-click saves once, and saving still works after logging in
- rate limits per IP and per account, rejected input not counting, and forged proxy headers being ignored
- concurrent submissions not overwriting each other
- saving a report for a logged-in user
- ownership: another user gets a 404 for your report, history lists only your own, and saving or viewing history requires login
- deleting: only the owner can delete a report (others get a 404), and deletes need a POST, so a link or prefetch can't remove anything
- the CV and JD extraction helpers' handling of headings, prose, boilerplate, and words that merely contain a heading keyword
- JSON parsing of plain, code-fenced, prose-wrapped, invalid and empty model responses

A custom test runner ([core/runner.py](core/runner.py)) swaps in plain static storage, so the suite runs from a clean checkout with no `collectstatic` step.

CI runs the suite, `manage.py check`, and a check for missing migrations on every push and pull request.

## Deployment

### Vercel

Vercel detects the Django project and serves `core/wsgi.py` as a function, so no `vercel.json` is needed.

1. Create a hosted Postgres database (for example Neon or Supabase). Vercel's filesystem is read-only, so SQLite can't be used there. The settings raise `ImproperlyConfigured` on Vercel if `DATABASE_URL` is missing.
2. Set `SECRET_KEY`, `GROQ_API_KEY` and `DATABASE_URL` in the Vercel project's settings. Leave `DEBUG` unset.
3. Apply migrations against the production database yourself, because the Vercel build doesn't run them:

   ```bash
   DATABASE_URL=postgresql://... python manage.py migrate
   ```

On Vercel the settings also switch on secure-only session and CSRF cookies and an HSTS header. CI runs `manage.py check --deploy` with Vercel's settings, so a change that weakens them fails the build.

`ALLOWED_HOSTS` and `CSRF_TRUSTED_ORIGINS` already accept `*.vercel.app` and the `VERCEL_URL`/`VERCEL_PROJECT_PRODUCTION_URL` values Vercel injects, so preview deployments work without changes.

> `.python-version` pins only the minor version (`3.12`). Pinning a patch release such as `3.12.8` fails the build, because uv only carries the latest patch of each minor version.

### Other WSGI hosts

The `Procfile` (`web: gunicorn core.wsgi`) works on Heroku-style platforms. Set the same environment variables, add your domain to `ALLOWED_HOSTS` and `CSRF_TRUSTED_ORIGINS`, and run `migrate` and `collectstatic` during release.

## Design decisions

- **Unsaved results live in the cache, not the session.** A full CV and report can be tens of kilobytes. Keeping them in the cache, with a 1-hour expiry, stops personal data from piling up in session rows. Each entry can only be opened by the browser session that created it; any other browser is redirected away.
- **Saving trusts nothing from the browser.** The save form posts a single token. The CV, job description, score and result are all read from the server-side cache, so a user can't edit the page and save a report with a forged score. Each cached analysis can be saved once, which also stops duplicate rows from a double-click.
- **Result ownership survives logging in.** The tokens a browser created are kept in its session data. Login rotates the session key but keeps the data, so you can run an analysis anonymously, log in, and still save it.
- **Rate limits are cheap and dependency-free.** Fixed-window counters live in the existing database cache: 15 analyses an hour per account and 5 per IP when anonymous, set in `ANALYSIS_RATE_LIMITS`. Behind Vercel the client IP comes from `X-Real-IP`, which Vercel sets itself. Elsewhere that header is ignored, so it can't be forged to dodge the limit.
- **Uploads are bounded before they are parsed.** Files are limited to 4 MB (under Vercel's 4.5 MB request limit) and PDFs to 10 pages. Word files are checked for their uncompressed size first, since a `.docx` is a zip archive that could expand enormously. Any parser failure becomes a friendly message, never a server error.
- **No live web search in the model call.** Groq's `browser_search` tool was tried, to get working links for learning resources. It ran a search for every gap, and each result added page content to the context: about 15 searches and 200k prompt tokens per analysis, around 30 seconds, and context-length errors on longer CVs. Without it, an analysis uses a few thousand tokens and takes a few seconds. Pathways name their resources instead of linking to them, because URLs written from memory are often broken.
- **Only reports you choose to save are stored.** Nothing is written to `GapAnalysis` until a logged-in user saves the report, and users can delete any saved report. Deleting is a POST behind a two-step confirmation built with `<details>`, so it needs no JavaScript.
- **Ownership is checked in every query.** Saved reports are always fetched with `user=request.user`, so guessing a report ID returns a 404, not someone else's CV.
- **Inputs are trimmed before the model call.** The extractors keep the sections that carry evidence or requirements. Heading matching is anchored to word boundaries, so "framework" isn't mistaken for a "work" heading, and a sentence like "5 years of experience…" isn't treated as an "Experience" heading. Bullet points are never treated as headings, and a heading's keyword has to appear in its first few words, so "- Good SQL skills, ideally PostgreSQL" stays a requirement instead of starting a "nice to have" section.
- **The model classifies; code scores.** Asking a model for a 0–100 score gave different numbers for the same CV and job description (80 to 90 across 8 runs). The model now sorts each stated requirement and nice-to-have into fixed categories (required or preferred; strong match, partial match or gap) at temperature 0, without scoring the role's day-to-day duties as if they were requirements, and `compute_match_score` turns those into a weighted score. The same 8 runs now all score 92, and every score can be traced back to the skills behind it.
- **Failures are friendly on the page and detailed in the logs.** The model call has a 30-second timeout and one retry. Timeouts, rate limits, outages and over-long inputs each map to a plain message such as "The analysis service is busy right now". The real exception goes to the `analyzer.views` log, because raw API errors can include request details that users shouldn't see.
- **LLM output is handled defensively.** Responses are parsed with a tolerant JSON extractor, and unexpected labels or malformed items are skipped rather than trusted. A failed parse shows an error state instead of a server error.
- **No frontend build step.** The UI is server-rendered with hand-written CSS, self-hosted fonts and about 40 lines of progressive-enhancement JavaScript. The app works with JavaScript turned off.

## Project structure

```text
skillmap-ai/
├── core/                 # Project settings, URLs, WSGI, custom test runner
├── analyzer/             # Main app
│   ├── helpers.py        # CV/JD extraction and JSON parsing
│   ├── uploads.py        # PDF/DOCX/TXT upload → text, with size limits
│   ├── ratelimit.py      # Per-user / per-IP analysis rate limiting
│   ├── scoring.py        # Match score computed from per-skill classifications
│   ├── views.py          # analyze, results, save, delete, history (+ the LLM prompt)
│   ├── models.py         # GapAnalysis
│   ├── templatetags/     # Score band filters
│   ├── templates/        # analyze, results, history
│   └── tests.py
├── accounts/             # allauth login and signup templates
├── templates/base.html   # Shared page shell
├── static/               # CSS, JS, self-hosted fonts
├── scripts/              # Standalone extraction check scripts
└── .github/workflows/    # CI
```

## Roadmap

- [x] Rate limiting on analysis requests
- [x] Save reports from the server-side cache instead of form fields
- [x] Upload a CV as PDF or DOCX
- [x] Timeouts and friendly error messages for model calls
- [x] Delete saved reports
- [ ] Schema validation for model output
- [ ] Verified learning-resource links (look up and check URLs on the server, not with model-side search)
- [ ] "Try with sample data" button
- [ ] Privacy page explaining what's stored and sent to the model
- [ ] Export a report as PDF

## Privacy note

Uploaded files are read in memory to extract their text and are never stored. When you run an analysis, the CV and job description text are sent to the [Groq API](https://groq.com/privacy-policy/) to generate the report. Unsaved results expire from the cache after one hour. Saved reports stay in the database until you delete them. Don't paste anything you aren't comfortable sending to a third-party model provider.

## License

Released under the [MIT License](LICENSE).

> Reports are generated by a language model and can be wrong. Check anything you plan to act on.
