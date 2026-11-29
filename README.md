# ResuMatch

Paste a resume + a job description, get a tailored rewrite rendered into a clean,
ATS-friendly PDF. **Python / FastAPI**, server-side-rendered (Jinja) frontend.

This repo currently implements **Part 1**: email/password auth and an internal
**PDF resume-template** system — name a template (with an optional style note),
and the Anthropic API (**Claude Sonnet 4.6**) generates the layout as Jinja
HTML + CSS. You can then edit it, preview it, and download it as a real
(selectable-text) PDF. Without an API key it falls back to a built-in layout.
The templates adhere to the target resume format:

- single column, ATS-friendly (no text-in-images)
- sections: Header (name / title / contact), Summary, Technical Skills,
  Experience, Education
- bold tech terms in Summary and Experience (not in the Skills list)

The resume-rewrite / job-description tailoring is the next part and will produce
the data these templates render.

## Stack

- FastAPI + Uvicorn
- Jinja2 server-side rendering
- SQLAlchemy 2.0 + SQLite
- Session-cookie auth (Starlette `SessionMiddleware`) + bcrypt
- WeasyPrint for HTML/CSS → PDF

WeasyPrint needs system libraries (pango, cairo, gobject). On Debian/Ubuntu:

```bash
sudo apt-get install -y libpango-1.0-0 libpangocairo-1.0-0 libgdk-pixbuf2.0-0 libffi-dev
```

(These were already present on the dev machine.)

## Run

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # then put your ANTHROPIC_API_KEY in .env
uvicorn app.main:app --reload
```

Then open http://127.0.0.1:8000 — you'll be sent to the login page. Sign up,
generate a template, and open its PDF.

Config is read from `.env` (gitignored): `ANTHROPIC_API_KEY` (required for AI
generation), optional `ANTHROPIC_MODEL` (default `claude-sonnet-4-6`),
`SESSION_SECRET`, and `DATABASE_URL`.

## Run with Docker

The image bundles WeasyPrint's system libraries, so it runs anywhere Docker does.

```bash
cp .env.example .env        # put your ANTHROPIC_API_KEY (+ optional ADMIN_*) in .env
docker compose up --build
```

Then open http://127.0.0.1:8000.

- Secrets/config are read from `.env` on the host (`env_file` in `docker-compose.yml`); `.env` is **not** baked into the image (see `.dockerignore`).
- The SQLite DB persists in the named volume `resume_data` (mounted at `/app/data`), surviving `docker compose down`/`up`. Wipe it with `docker compose down -v`.
- Set a real `SESSION_SECRET` in `.env` for anything shared.

## Layout

```
app/
  main.py            FastAPI app, middleware, startup, auth-redirect handler
  config.py          env-driven settings
  database.py        engine, session, init_db
  models.py          User, Template
  security.py        bcrypt hashing
  deps.py            current-user / require-user deps, Jinja env
  pdf.py             render template HTML+CSS to HTML / PDF (WeasyPrint)
  default_layout.py  the built-in target-adhering layout (fallback for generation)
  llm.py             generate template HTML/CSS via the Anthropic API (Sonnet 4.6)
  sample_data.py     sample resume used to preview templates
  routers/
    auth.py          signup / login / logout
    templates.py     template CRUD, HTML preview, PDF
  templates/         Jinja SSR pages
```
