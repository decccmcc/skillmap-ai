# Skillmap AI

Skillmap AI is a Django application for comparing a CV against a job description and returning a structured gap analysis. The current flow accepts pasted text, stores the request as a `GapAnalysis` record, summarizes the inputs, sends them to a Groq model, and renders the result in a browser-friendly report.

## What It Does

- Accepts CV text, job description text, and an optional job title.
- Extracts a compact summary of the CV and job description before the model call.
- Produces a JSON response with a match score, summary, gaps, and matches.
- Persists every analysis in SQLite by default, or another database when `DATABASE_URL` is set.
- Exposes a simple Django admin site for inspecting stored analyses.

## Tech Stack

- Python 3 and Django 6
- SQLite for local development
- `dj-database-url` for optional database configuration from `DATABASE_URL`
- Groq for the primary analysis flow
- Google GenAI libraries are included for local experiments and test scripts
- A hand-written stylesheet with self-hosted webfonts, no CSS framework or CDN

## Project Layout

- `core/` Django project settings and URL routing
- `analyzer/` app with models, views, helpers, and templates
- `accounts/` app with the allauth login and signup templates
- `templates/base.html` shared page shell
- `static/` stylesheet, enhancement script, and self-hosted fonts
- `scripts/` standalone helper scripts for testing extraction behavior
- `test_extraction_logging.py` local script for checking summary extraction and logging
- `test_gemini.py` local script for checking Gemini connectivity

## Requirements

- Python 3.11 or newer is recommended
- A virtual environment
- A Groq API key for the main analysis endpoint
- Optional Gemini API key if you want to run the Gemini test script

## Setup

Create and activate a virtual environment, then install dependencies:

```bash
python -m venv .venv
source .venv/Scripts/activate
pip install -r requirements.txt
```

On Windows PowerShell, activate the environment with:

```powershell
.venv\Scripts\Activate.ps1
```

Create a `.env` file in the project root with the environment variables you need. At minimum, the main app expects:

```env
SECRET_KEY=your-secret-key
DEBUG=True
GROQ_API_KEY=your-groq-api-key
```

Optional settings:

```env
DATABASE_URL=postgresql://user:password@host:5432/dbname
GEMINI_API_KEY=your-gemini-api-key
```

## Running The App

Apply migrations and start the development server:

```bash
python manage.py migrate
python manage.py runserver
```

Open `http://127.0.0.1:8000/` and paste a CV plus a job description to generate a report.

The result page is available at `/results/<id>/`, where `<id>` is the stored analysis ID.

## Admin

Create a superuser if you want to inspect `GapAnalysis` records in Django admin:

```bash
python manage.py createsuperuser
```

Then visit `/admin/`.

## Testing And Local Scripts

Run the Django test suite with:

```bash
python manage.py test
```

Useful local scripts:

```bash
python test_extraction_logging.py
python test_gemini.py
```

`test_extraction_logging.py` exercises the CV and job description summarizers and prints the extracted text. `test_gemini.py` is a standalone check for Gemini API access and is separate from the main Groq-backed analysis flow.

## How The Analysis Flow Works

1. The form submits CV text, job description text, and job title to the root URL.
2. The app stores the request in the `GapAnalysis` model with a `pending` status.
3. Helper functions trim the inputs down to the most relevant sections.
4. The trimmed text is sent to Groq using a JSON-focused prompt.
5. The response is parsed, stored, and rendered in the results view.

## Data Model

`GapAnalysis` stores:

- `cv_text` and `jd_text` for the original input
- `job_title` for context
- `status` with `pending`, `complete`, or `failed`
- `result` as structured JSON from the model
- `match_score` as a numeric summary of fit
- `created_at` for timestamping analyses

## Deploying To Vercel

Vercel detects the Django project and serves `core/wsgi.py` as a function, so no
`vercel.json` is required. Two things about the environment matter:

- `.python-version` pins the minor version (`3.12`), not a patch release. Pinning
  an exact patch such as `3.12.8` fails the build with
  `No interpreter found for Python 3.12.8`, because uv only carries the latest
  patch of each minor in its download list.
- Vercel's filesystem is read only and each function instance is separate, so the
  default SQLite database cannot be used. `DATABASE_URL` must point at a hosted
  Postgres database, and settings raise `ImproperlyConfigured` on Vercel if it is
  missing rather than silently falling back to SQLite.

Set these environment variables on the Vercel project:

```env
SECRET_KEY=your-secret-key
GROQ_API_KEY=your-groq-api-key
DATABASE_URL=postgresql://user:password@host:5432/dbname
```

Leave `DEBUG` unset in production. `ALLOWED_HOSTS` and `CSRF_TRUSTED_ORIGINS`
already accept `*.vercel.app` along with the `VERCEL_URL` and
`VERCEL_PROJECT_PRODUCTION_URL` values Vercel injects, so preview deployments
work without further changes.

Migrations do not run during a Vercel build. Apply them yourself against the same
database before the first request:

```bash
DATABASE_URL=... python manage.py migrate
```

That also creates the `analysis_cache` table the unsaved-result cache needs.

## Notes

- The app logs extraction summaries in the console when Django logging is enabled.
- If `GROQ_API_KEY` is missing, the analysis request will fail cleanly and the results page will show the error payload.
- `DATABASE_URL` overrides the default SQLite database when present, and is required on Vercel.

## License

No license has been added yet. Add one before distributing the project publicly.