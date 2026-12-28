AGENTS.md — Omowe (Scholarship AI Agent & ML Tracker)

1. Project Overview

Omowe is a platform that automates scholarship and graduate program discovery, verification, ML ranking, deadline risk forecasting, and ongoing reminder alerts.

Users converse with a live Profiler Agent about their academic background, strengths/weaknesses, preferred countries, funding needs (full, partial, self), test waivers, and target program count range (e.g., 3–5, 10–12, 25–150). The platform searches official institutional sources, extracts evidence-grounded deadlines and document/essay requirements, scores fit and extraction confidence with real ML models, clusters deadlines to flag bottleneck weeks, and compiles everything into an editable live spreadsheet with .xlsx/.csv/.ics exports, optional Google Sheets sync, change detection, and scheduled email digests (daily / bi-daily / weekly).

Primary goal: Personal production tool for real application cycles and a public, incognito-testable submission for the Festivity with Data challenge (AI Agents primary track with benchmarked ML components).

Hard principle: No dummy/fake data. Every program row in the database must come from a real fetched URL with source_url, scraped_at, and a verbatim evidence_snippet.

2. Tech Stack

Language: Python 3.11+

Backend API: FastAPI + Uvicorn (REST + SSE live execution trace streaming)

Frontend UI: Streamlit (st.data_editor for live editable grid, chat interface, charts, ML Evaluation tab)

Database: SQLAlchemy ORM supporting PostgreSQL (Supabase/Neon free tier in production) and SQLite/libSQL for local dev

Scraping & Parsing: httpx (async), beautifulsoup4 / trafilatura, pypdf / PyMuPDF, urllib.robotparser, optional playwright fallback for JS-rendered pages

LLM & Search: Provider-agnostic wrappers via env vars (OPENAI_API_KEY / GEMINI_API_KEY / GROQ_API_KEY, plus search API key. Do not use Tavily or Brave; implement a pluggable agent/search.py using only the providers in app/config.py}

ML Stack: sentence-transformers (semantic embeddings + cosine similarity), scikit-learn (Logistic Regression / HistGradientBoostingClassifier for extraction confidence, DBSCAN/K-Means for deadline clustering, Ridge/Logistic for online preference re-ranking), numpy, pandas, joblib

Exports & Alerts: openpyxl (multi-tab .xlsx), icalendar (.ics with VALARM), optional gspread / Google Sheets API, smtplib or Resend/Brevo transactional API for email digests

Scheduler: GitHub Actions cron workflow (.github/workflows/scheduler.yml)

Validation & Testing: pydantic v2, pytest, pytest-asyncio, ruff

Use Gmail SMTP (smtplib + STARTTLS on port 587) for email digests. Do not add Brevo or Resend SDKs.

3. Folder Structure

omowe/
├── app/
│   ├── main.py                 # FastAPI entrypoint (REST + SSE live trace)
│   ├── ui_streamlit.py         # Interactive UI (Chat, Live Sheet, Risk Charts, Eval)
│   ├── schemas.py              # Pydantic models (ApplicantProfile, ProgramRecord, etc.)
│   └── config.py               # Env vars, LLM/search providers, rate limits
├── agent/
│   ├── profiler.py             # Conversational intake + JSON constraint extraction
│   ├── planner.py              # Query expansion by choice tier, country & funding
│   ├── scraper.py              # Async HTTP + PDF + optional Playwright fallback + robots
│   ├── extractor.py            # Evidence-grounded deadline/docs extraction
│   ├── differ.py               # Snapshot hashing & change-detection alerts
│   └── pipeline.py             # Job runner (Quick Live Mode + Deep Campaign Queue)
├── ml/
│   ├── ranker.py               # Hybrid sentence-transformer + structured feature ranker
│   ├── confidence_model.py     # Extraction confidence & cycle-status classifier
│   ├── clustering.py           # Deadline bottleneck clustering & risk forecaster
│   ├── feedback_reranker.py    # Online ridge/logistic preference re-ranker
│   └── train_confidence.py     # Reproducible training + CV evaluation script
├── exports/
│   ├── spreadsheet.py          # Multi-tab XLSX / CSV + optional Google Sheets sync
│   ├── calendar_ics.py         # .ics generator with 30/14/3-day VALARM reminders
│   └── digest.py               # HTML email renderer + SMTP/API sender
├── db/
│   ├── models.py               # SQLAlchemy schema (Postgres / SQLite compatible)
│   └── repository.py           # CRUD, workspace isolation, manual-override locking
├── scripts/
│   ├── run_scheduled_digest.py # Called by GitHub Actions cron (daily/bi-daily/weekly)
│   └── run_change_monitor.py   # Scheduled re-checker for tracked URLs
├── notebooks/
│   └── ml_evaluation.ipynb     # Metrics, ablations, feature importances for reviewers
├── tests/                      # Unit & integration tests
└── .github/workflows/
    └── scheduler.yml           # Free cron trigger for change diffs + email digests


4. Architecture & Schema Rules

Execution Modes (Same Engine)

Quick Live Mode (3–10 programs): Streams live SSE step logs (Parsed profile → Planned queries → Fetched URLs → Verified deadlines → Scored & clustered) while updating the workspace table in real time.

Deep Campaign Mode (11–150 programs): Persists a scrape_job queue in the DB and processes batches asynchronously with polite per-domain concurrency (3–5 max), retry backoff, and per-program checkpointing so runs survive restarts or rate limits.

Core Database Tables (db/models.py)

workspaces: id, owner_email, email_verified, digest_freq (daily/bidaily/weekly), last_digest_sent_at

applicant_profiles: workspace_id, raw_chat_history, structured_json (choices, GPA, funding, countries, target_min, target_max, waivers)

programs: id, canonical_url (unique), institution, program_name, degree, country, funding_type, admission_deadline, funding_deadline, priority_deadline, cycle_status, docs_and_essays_json, evidence_snippet, confidence_label, confidence_score, scraped_at, snapshot_hash

workspace_programs: workspace_id, program_id, manual_overrides_json, user_status (shortlist/maybe/skip/applied/submitted), fit_score, score_breakdown_json, risk_tier, recommended_start_date, rank_position

scrape_jobs: id, workspace_id, mode (quick/deep), target_count, completed_count, status, trace_log_json, created_at

change_events: id, program_id, field_changed, old_value, new_value, detected_at

Non-Negotiable Data Rules

Workspace Isolation: All user state, manual edits, and statuses live in workspace_programs. Shared programs cache real scraped institutional records keyed by canonical_url.

Manual Override Locking: Re-scrapes may update programs and emit change_events, but MUST NEVER overwrite a user's manual_overrides_json fields.

Deadline Separation: Always store admission_deadline, funding_deadline, and priority_deadline separately—never collapse them into one field.

Evidence Grounding: Reject or mark Verify Manually any extracted deadline lacking a matching verbatim evidence_snippet from the fetched HTML/PDF text.

No Fake Admission Probabilities: Never output fabricated acceptance odds %. Use transparent hybrid fit scores, calibrated extraction confidence (High Confidence / Verify Manually / Stale Cycle), and deadline workload risk tiers (Low / Moderate / High).

5. Coding Conventions

Type Hints & Schemas: Use Python type annotations everywhere; validate all LLM outputs, API payloads, and scraper results with Pydantic v2 (app/schemas.py).

Async I/O: Keep network scraping, LLM calls, and SSE streaming async (httpx.AsyncClient). Use bounded semaphores for concurrency.

Configuration: Never hardcode API keys, emails, or database URLs. Read all secrets via app/config.py and keep a documented .env.example.

Modularity: Keep agent/, ml/, exports/, and db/ strictly decoupled from Streamlit UI code so scripts and GitHub Actions can import them directly without UI dependencies.

Error Handling: Fail gracefully per URL inside batch jobs—log the error into trace_log_json, skip/flag the failed URL, and continue processing the remaining queue.

6. Verification Commands

Run these from the repository root after meaningful changes:

# Lint & format check
ruff check .

# Run test suite
pytest -q

# Start FastAPI backend locally
uvicorn app.main:app --reload --port 8000

# Start Streamlit UI locally (separate terminal)
streamlit run app/ui_streamlit.py

# Train & evaluate confidence classifier
python -m ml.train_confidence

# Dry-run scheduled jobs
python -m scripts.run_change_monitor --dry-run
python -m scripts.run_scheduled_digest --dry-run


7. Agent Guardrails

Always read PROGRESS.md first before starting work, and update PROGRESS.md (checkboxes, Completed Files, API/Schema Summary, Next Slice Instructions) at the end of every run.

Do not create dummy/mock seed data in application code or databases. Tests may use local fixtures inside tests/ only.

Respect robots.txt and per-domain rate limits in agent/scraper.py.

Never commit .env, credentials, or service-account JSON files.

Verify email ownership before sending scheduled or test digests to any external address.

Prefer small, working vertical edits over sprawling speculative refactors; keep existing passing tests green.

Use Gmail SMTP (smtplib + STARTTLS on port 587) for email digests. Do not add Brevo or Resend SDKs.