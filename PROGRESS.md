PROGRESS.md — Omowe Build Tracker

Current Status: Not Started

Build Slices Checklist

Slice 1 — Foundation, Database & Verified Scraper

[ ] Scaffold project folders, requirements.txt / pyproject.toml, .env.example, and app/config.py

[ ] Implement Pydantic contracts in app/schemas.py (ApplicantProfile, ProgramRecord, ScoreBreakdown, ChangeEvent, ScrapeJob)

[ ] Implement SQLAlchemy models in db/models.py (Postgres + SQLite compatible) and CRUD repository in db/repository.py with workspace isolation and manual_overrides_json locking

[ ] Build agent/scraper.py (async HTTP + trafilatura/BS4 + PDF parsing via PyMuPDF/pypdf + robots.txt + optional Playwright fallback + bounded concurrency)

[ ] Build agent/extractor.py (schema-validated extraction separating Admission/Funding/Priority deadlines, cycle_status, docs_and_essays_json, and verbatim evidence_snippet verification)

[ ] Verify end-to-end extraction on 5 real institutional scholarship pages and add unit tests in tests/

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

[ ] Build exports/digest.py (in-app HTML digest preview + email verification flow + SMTP/Resend/Brevo sender supporting daily / bi-daily / weekly frequencies and lead-time filters)

[ ] Implement scripts/run_change_monitor.py, scripts/run_scheduled_digest.py, and .github/workflows/scheduler.yml

[ ] Final verification: run real deep scrapes for personal profiles, test incognito accessibility, confirm .xlsx/.ics downloads and digest preview, and prepare Festivity with Data submission copy & test instructions

Completed Files

API / Schema Summary

Next Slice Instructions

Start with Slice 1 — Foundation, Database & Verified Scraper. Inspect the empty repo, create the folder structure, app/config.py, app/schemas.py, db/models.py, and db/repository.py first, then implement agent/scraper.py and agent/extractor.py with unit tests. Update this file once Slice 1 is complete.
