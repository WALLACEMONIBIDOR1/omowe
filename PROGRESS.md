PROGRESS.md — Omowe Build Tracker

Current Status: Slice 1 Complete (Foundation, Database & Verified Scraper)

Build Slices Checklist

Slice 1 — Foundation, Database & Verified Scraper

[x] Scaffold project folders, requirements.txt / pyproject.toml, .env.example, and app/config.py

[x] Implement Pydantic contracts in app/schemas.py (ApplicantProfile, ProgramRecord, ScoreBreakdown, ChangeEvent, ScrapeJob)

[x] Implement SQLAlchemy models in db/models.py (Postgres + SQLite compatible) and CRUD repository in db/repository.py with workspace isolation and manual_overrides_json locking

[x] Build agent/scraper.py (async HTTP + trafilatura/BS4 + PDF parsing via PyMuPDF/pypdf + robots.txt + optional Playwright fallback + bounded concurrency)

[x] Build agent/extractor.py (schema-validated extraction separating Admission/Funding/Priority deadlines, cycle_status, docs_and_essays_json, and verbatim evidence_snippet verification)

[x] Verify end-to-end extraction on 5 real institutional scholarship pages and add unit tests in tests/

Slice 2 — Agentic Intake, Async Queue & Live UI (Quick + Deep Modes)

[ ] Build agent/profiler.py (multi-turn conversational intake extracting validated ApplicantProfile with choices, GPA, strengths/gaps, countries, funding tier, waivers, and target_min–target_max)

[ ] Build agent/planner.py (query expansion weighted toward .edu, .ac.*, .gov, and official foundations)

[ ] Build agent/pipeline.py (unified runner supporting Quick Live Mode 3–10 programs with live trace callbacks and Deep Campaign Mode 11–150 programs with per-program DB checkpointing)

[ ] Build app/main.py (FastAPI REST endpoints + SSE live execution trace streaming)

[ ] Build app/ui_streamlit.py (Conversational chat panel, mode selector, live execution trace log, and editable st.data_editor spreadsheet with manual override locking and evidence side-panel)

[ ] Add tests covering profiler JSON extraction, job checkpointing, and workspace isolation

Slice 3 — All 4 ML Modules & Evaluation Notebook (can parallelize ML modules once Slice 1 schema is stable)

[ ] Build ml/ranker.py (hybrid sentence-transformers cosine similarity + structured features: GPA margin, funding match, country match, waiver compatibility, choice tier + user-adjustable weights)

[ ] Build ml/confidence_model.py and ml/train_confidence.py (train Logistic Regression / HistGradientBoostingClassifier on real fetched page/extraction signals with stratified CV, saving model artifact via joblib and classifying High Confidence / Verify Manually / Stale Cycle)

[ ] Build ml/clustering.py (temporal deadline clustering via DBSCAN/K-Means + workload effort score outputting bottleneck weeks, recommended_start_date, and risk_tier)

[ ] Build ml/feedback_reranker.py (online regularized Ridge/Logistic preference re-ranker updating unreviewed rows when users mark Shortlist / Maybe / Skip, showing rank-delta badges)

[ ] Wire ML scores, confidence badges, risk charts/heatmap, and online re-ranking into app/main.py and app/ui_streamlit.py

[ ] Create notebooks/ml_evaluation.ipynb documenting CV metrics, confusion matrix, and feature importances for the ML Evaluation tab & reviewers

Slice 4 — Change Detection, Exports, Email Digests & Deployment

[ ] Build agent/differ.py (normalized snapshot hashing and change_events diff logging when deadlines, cycle status, funding, or requirements change)

[ ] Build exports/spreadsheet.py (multi-tab .xlsx — Programs, Deadlines & Risk, Essay & Docs Checklist, Change Log — plus .csv and optional Google Sheets sync)

[ ] Build exports/calendar_ics.py (.ics generator for Admission, Funding, Priority, and Recommended Start dates with 30-day, 14-day, and 3-day VALARM triggers)

[ ] Build exports/digest.py (in-app HTML digest preview + email verification flow + Gmail SMTP sender supporting daily / bi-daily / weekly frequencies and lead-time filters)

[ ] Implement scripts/run_change_monitor.py, scripts/run_scheduled_digest.py, and .github/workflows/scheduler.yml

[ ] Final verification: run real deep scrapes for personal profiles, test incognito accessibility, confirm .xlsx/.ics downloads and digest preview, and prepare Festivity with Data submission copy & test instructions

Completed Files

Project root
- requirements.txt — Slice 1 dependency list (httpx, beautifulsoup4, lxml, trafilatura, pypdf, pydantic, pydantic-settings, sqlalchemy, ddgs, pytest, pytest-asyncio, ruff)
- pyproject.toml — ruff (line length 100, py311) and pytest config (asyncio_mode=auto)
- .gitignore — ignores .env, local DB files, caches, venv, credentials
- .env.example — fixed broken Scraper Guardrails header and added TINYFISH_SEARCH_URL, EXA_SEARCH_URL, SCRAPER_DOMAIN_DELAY_SECONDS, SCRAPER_ALLOW_PLAYWRIGHT

app/
- app/config.py — added tinyfish_search_url, exa_search_url, scraper_domain_delay_seconds, scraper_allow_playwright
- app/schemas.py — Pydantic v2 contracts and enums

agent/
- agent/search.py — pluggable search (tinyfish, exa, ddgs only); Tavily and Brave are not supported
- agent/scraper.py — async httpx scraper with robots.txt cache, per-domain delay, global semaphore, HTML/PDF text extraction, optional Playwright fallback, canonicalize_url, normalize_text, text_hash
- agent/extractor.py — rule-based evidence-grounded extraction of deadline types, cycle status, degree, country, funding type, docs/essays, confidence label, verbatim evidence check, enforce_evidence

db/
- db/models.py — SQLAlchemy 2.x models for workspaces, applicant_profiles, programs, workspace_programs, scrape_jobs, change_events
- db/repository.py — Repository with workspace isolation, manual-override locking, change_events on re-scrape, profile and scrape job CRUD

scripts/
- scripts/verify_slice1.py — CLI verification for 5 real institutional pages (--dry-run, --urls, --db, --owner-email)

tests/
- tests/test_extractor.py — separate deadlines, evidence verification/rejection, stale cycle, missing deadline, year inference, date parsing, URL canonicalization
- tests/test_repository.py — workspace isolation, manual override locking, change events, unchanged re-scrape, profile/job CRUD

API / Schema Summary

Enums (app/schemas.py)
- FundingType: full | partial | self | unspecified
- CycleStatus: open | closing_soon | closed | stale | unknown
- ConfidenceLabel: High Confidence | Verify Manually | Stale Cycle
- UserStatus: shortlist | maybe | skip | applied | submitted
- RiskTier: Low | Moderate | High
- ScrapeMode: quick | deep; ScrapeJobStatus: queued | running | completed | partial | failed
- DigestFrequency: daily | bidaily | weekly

Models (app/schemas.py)
- ApplicantProfile: choices, gpa, strengths, gaps, countries, funding_need, waivers, target_min, target_max (target_max >= target_min)
- ProgramRecord: source_url, canonical_url, institution, program_name, degree, country, funding_type, admission_deadline, funding_deadline, priority_deadline (all separate dates), cycle_status, docs_and_essays, evidence_snippet (min length 1), confidence_label, confidence_score, scraped_at, snapshot_hash
- DocsAndEssayItem: item, kind (document/essay/test/other), required, evidence_snippet
- ScoreBreakdown: semantic_similarity, gpa_margin, funding_match, country_match, waiver_compatibility, choice_tier, final_score, weights
- ChangeEvent, ScrapeJob, FetchedPage (incl. title, site_name, robots_allowed, error), SearchResult, ExtractionResult

Database (db/models.py)
- workspaces: id, owner_email (unique), email_verified, digest_freq, last_digest_sent_at, created_at
- applicant_profiles: id, workspace_id, raw_chat_history (JSON), structured_json (JSON), created_at, updated_at
- programs: id, canonical_url (unique), source_url, institution, program_name, degree, country, funding_type, admission_deadline, funding_deadline, priority_deadline, cycle_status, docs_and_essays_json, evidence_snippet, confidence_label, confidence_score, scraped_at, snapshot_hash, created_at, updated_at
- workspace_programs: id, workspace_id, program_id, manual_overrides_json, user_status, fit_score, score_breakdown_json, risk_tier, recommended_start_date, rank_position, timestamps; unique (workspace_id, program_id)
- scrape_jobs: id, workspace_id, mode, target_count, completed_count, status, trace_log_json, created_at, updated_at
- change_events: id, program_id, field_changed, old_value, new_value, detected_at

Repository (db/repository.py)
- make_engine(database_url); Repository(engine).init_db()
- get_or_create_workspace, get_workspace, upsert_profile
- upsert_program(record, workspace_id=None, user_status=None) -> (Program, list[ChangeEvent]); diffs TRACKED_FIELDS and logs change_events; never overwrites manual_overrides_json or user_status
- get_program_by_url, link_program_to_workspace
- update_workspace_program(...) merges manual_overrides by key (replace_overrides=True replaces all); updates user_status, fit_score, score_breakdown, risk_tier, recommended_start_date, rank_position
- get_effective_program(workspace_id, program_id), list_workspace_programs(workspace_id); override keys win in the effective view
- list_change_events, create_scrape_job, update_scrape_job, get_scrape_job

Search (agent/search.py)
- SearchProvider.search(query, max_results) -> list[SearchResult]
- get_search_provider(settings) uses Settings.search_provider: tinyfish (Bearer + TINYFISH_SEARCH_URL), exa (x-api-key + EXA_SEARCH_URL), ddgs (no key)
- SearchError on missing key or HTTP failure

Scraper & Extractor
- Scraper(settings).fetch(url) -> FetchedPage (never raises); fetch_many(urls) concurrent; robots.txt checked per origin; per-domain delay; PDF via pypdf
- extract_record(page, institution_hint=None, program_hint=None, country_hint=None, today=None) -> ExtractionResult
- verify_evidence(snippet, text) checks whitespace-normalized verbatim match; enforce_evidence drops records with non-verbatim snippets

Slice 1 Verification Results (run 2026-12-28, SQLite ./omowe.db)
- pytest -q: 11 passed
- ruff check .: All checks passed
- python -m scripts.verify_slice1: 5/5 evidence-verified records stored
  1. UOW (uow.edu.au) — admission 2027-01-17, closing_soon, High Confidence
  2. UCL Faculty of Social & Historical Sciences — admission 2027-01-08, closing_soon, High Confidence
  3. reading.ac.uk — Postgraduate Scholarships — admission 2027-01-28, open, High Confidence
  4. Vanderbilt University — funding 2026-12-01, priority 2027-01-22, closing_soon, High Confidence
  5. csus.edu PDF — admission 2027-03-02, open, High Confidence
- Every stored row has source_url, scraped_at, and evidence_snippet checked verbatim in fetched text.

Next Slice Instructions

Start Slice 2 — Agentic Intake, Async Queue & Live UI.
1. Build agent/profiler.py: multi-turn chat using the configured LLM (OpenAI-compatible/Gemini/Groq via app/config.py) that extracts a validated ApplicantProfile (choices, GPA, strengths/gaps, countries, funding_need, waivers, target_min, target_max). Keep LLM calls async and validate with Pydantic.
2. Build agent/planner.py: expand queries by choice tier, country, funding, and target .edu / .ac.* / .gov / official foundation domains. Use agent/search.py only.
3. Build agent/pipeline.py: unified runner. Quick Live Mode (3–10 programs) emits live trace callbacks; Deep Campaign Mode (11–150) persists scrape_jobs, processes batches with bounded per-domain concurrency, retries with backoff, and checkpoints per program in DB. Reuse Scraper and extractor.extract_record; fill canonical_url with canonicalize_url before upsert_program.
4. Build app/main.py (REST + SSE) and app/ui_streamlit.py (chat, mode selector, live trace, editable st.data_editor with override locking and evidence panel).
5. Add tests for profiler JSON extraction, job checkpointing, and workspace isolation through the pipeline.
Note: Keep email code out until Slice 4 (Gmail SMTP only). Do not create dummy seed data.
