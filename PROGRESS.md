PROGRESS.md — Omowe Build Tracker

Current Status: Slice 3 Complete (All 4 ML Modules, Evaluation Notebook & ML UI Wiring)

Build Slices Checklist

Slice 1 — Foundation, Database & Verified Scraper

[x] Scaffold project folders, requirements.txt / pyproject.toml, .env.example, and app/config.py

[x] Implement Pydantic contracts in app/schemas.py (ApplicantProfile, ProgramRecord, ScoreBreakdown, ChangeEvent, ScrapeJob)

[x] Implement SQLAlchemy models in db/models.py (Postgres + SQLite compatible) and CRUD repository in db/repository.py with workspace isolation and manual_overrides_json locking

[x] Build agent/scraper.py (async HTTP + trafilatura/BS4 + PDF parsing via PyMuPDF/pypdf + robots.txt + optional Playwright fallback + bounded concurrency)

[x] Build agent/extractor.py (schema-validated extraction separating Admission/Funding/Priority deadlines, cycle_status, docs_and_essays_json, and verbatim evidence_snippet verification)

[x] Verify end-to-end extraction on 5 real institutional scholarship pages and add unit tests in tests/

Slice 2 — Agentic Intake, Async Queue & Live UI (Quick + Deep Modes)

[x] Build agent/profiler.py (multi-turn conversational intake extracting validated ApplicantProfile with choices, GPA, strengths/gaps, countries, funding tier, waivers, and target_min–target_max)

[x] Build agent/planner.py (query expansion weighted toward .edu, .ac.*, .gov, and official foundations)

[x] Build agent/pipeline.py (unified runner supporting Quick Live Mode 3–10 programs with live trace callbacks and Deep Campaign Mode 11–150 programs with per-program DB checkpointing)

[x] Build app/main.py (FastAPI REST endpoints + SSE live execution trace streaming)

[x] Build app/ui_streamlit.py (Conversational chat panel, mode selector, live execution trace log, and editable st.data_editor spreadsheet with manual override locking and evidence side-panel)

[x] Add tests covering profiler JSON extraction, job checkpointing, and workspace isolation

Slice 3 — All 4 ML Modules & Evaluation Notebook (can parallelize ML modules once Slice 1 schema is stable)

[x] Build ml/ranker.py (hybrid sentence-transformers cosine similarity + structured features: GPA margin, funding match, country match, waiver compatibility, choice tier + user-adjustable weights)

[x] Build ml/confidence_model.py and ml/train_confidence.py (train Logistic Regression / HistGradientBoostingClassifier on real fetched page/extraction signals with stratified CV, saving model artifact via joblib and classifying High Confidence / Verify Manually / Stale Cycle)

[x] Build ml/clustering.py (temporal deadline clustering via DBSCAN/K-Means + workload effort score outputting bottleneck weeks, recommended_start_date, and risk_tier)

[x] Build ml/feedback_reranker.py (online regularized Ridge/Logistic preference re-ranker updating unreviewed rows when users mark Shortlist / Maybe / Skip, showing rank-delta badges)

[x] Wire ML scores, confidence badges, risk charts/heatmap, and online re-ranking into app/main.py and app/ui_streamlit.py

[x] Create notebooks/ml_evaluation.ipynb documenting CV metrics, confusion matrix, and feature importances for the ML Evaluation tab & reviewers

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

Slice 2 Completed Files

agent/
- agent/llm.py — async LLM wrapper for gemini, groq, openrouter via get_settings(); LLMError; Gemini key never appears in errors; Groq retries json_validate_failed then drops response_format
- agent/profiler.py — conversational ProfilerAgent; JSON extraction (markdown fences tolerated), merge_profile, compute_missing_fields, Pydantic validation with one retry
- agent/planner.py — plan_queries: official .edu/.ac.*/.gov/foundation site: queries per choice tier and country, global foundations, dedupe, priority sort, capped
- agent/pipeline.py — Pipeline: Candidate checkpoint event, Quick (3–10) and Deep (11–150) modes, sequential fetch/extract/save with live trace events, retry with backoff, per-event trace checkpoint in scrape_jobs.trace_log_json, resume restores candidates and skips saved URLs, CancelledError returns job to queued
- agent/extractor.py — added weak-name detection, derive_name_hints, and .ca country inference

app/
- app/main.py — create_app() FastAPI factory; GET /health, POST /api/workspaces, GET /api/workspaces/{id}, POST /api/workspaces/{id}/profiler/turn, POST /api/jobs (202 + background task), GET /api/jobs/{id}, GET /api/workspaces/{id}/jobs, GET /api/jobs/{id}/trace (SSE with heartbeat), GET /api/workspaces/{id}/programs, PATCH /api/workspaces/{id}/programs/{program_id} (override validation, None clears)
- app/ui_streamlit.py — owner/workspace sidebar, chat panel, mode and target selector, live SSE trace, editable st.data_editor sheet saving via PATCH, evidence panel

config / deps
- app/config.py — added llm_timeout_seconds, pipeline_search_results_per_query, pipeline_max_retries, pipeline_retry_backoff_seconds, pipeline_search_concurrency
- app/schemas.py — added ChoiceTier, ChatMessage, ProfilerTurn, PlannedQuery, WorkspaceCreateRequest, ProfilerTurnRequest, JobCreateRequest, WorkspaceProgramPatch, MANUAL_OVERRIDE_FIELDS, DATE_OVERRIDE_FIELDS; structured first/second/third_choice, gpa_scale, targets_set; target range le=150
- requirements.txt — added fastapi, uvicorn[standard], streamlit, pandas
- .env.example — documented Slice 2 settings

tests/
- tests/test_profiler.py, tests/test_planner.py, tests/test_extractor_hints.py, tests/test_pipeline.py, tests/test_api.py, tests/test_llm.py

Slice 2 API Additions
- POST /api/workspaces/{id}/profiler/turn -> {reply, profile, missing_fields, ready, history}
- POST /api/jobs {workspace_id, mode, target_count?} -> 202 job; 409 if no profile; 422 if target out of range
- GET /api/jobs/{id}/trace -> SSE events: trace, done; headers Cache-Control: no-cache, X-Accel-Buffering: no; heartbeat comment every 15s
- PATCH /api/workspaces/{id}/programs/{program_id} {user_status?, manual_overrides?}; unknown keys/dates/funding_type -> 422; None clears one override
- Repository additions: get_latest_profile, list_scrape_jobs; _effective_dict includes scraped_values; update_workspace_program removes overrides set to None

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

Slice 2 Verification Results (run 2026-12-28, SQLite ./omowe.db, provider Groq + Exa)
- ruff check .: All checks passed
- pytest -q: 35 passed
- Live profiler chat (2 turns) through POST /api/workspaces/{id}/profiler/turn: 200, profile updated (first_choice Data Science/Canada, gpa 3.8/4.0, funding full, target 10–12, missing_fields [])
- Live Quick job (target 3): SSE 200, status completed 3/3 in 45.1s; 3 real programs saved with source_url, scraped_at, verbatim evidence_snippet; 2 pages rejected with no evidence-grounded deadline
- Live Deep job (target 11): SSE 200, 195 trace events including plan, search, candidates checkpoint, queue, fetch, extract, save; status partial 8/11 in 281.5s (pages with no grounded deadline rejected; several domains failed DNS/SSL)
- Workspace has 11 saved programs after both runs; fit_score, risk_tier, rank_position are NULL (left for Slice 3)
- Streamlit app starts on 127.0.0.1:8501 (HTTP 200) and AppTest run shows no exceptions; not visually reviewed in a browser

Slice 3 Completed Files

ml/
- ml/__init__.py — package marker
- ml/confidence_features.py — 14 observable features (official/aggregator domain, explicit target year, structured date, stale keyword, PDF flag, evidence_verified, snippet length ratio, deadline type count, days to earliest deadline, deadline in past, docs count, title present, upcoming deadline); features_from_page and features_from_program; FEATURE_NAMES
- ml/confidence_model.py — load_artifact, predict_from_features, classify_extraction, classify_program; guard keeps no-evidence records at Verify Manually; falls back to rules when no model artifact exists
- ml/train_confidence.py — reproducible StratifiedKFold CV for LogisticRegression and HistGradientBoostingClassifier; picks best macro-F1, prefers LogisticRegression when within 0.02; feature importance via mean abs coefficient or permutation importance; saves confidence_model.joblib and confidence_metrics.json; CLI `python -m ml.train_confidence`
- ml/ranker.py — HybridFitRanker with lazy sentence-transformers embeddings (all-MiniLM-L6-v2, cached by text hash), structured features (gpa_margin, funding_match, country_match, waiver_compatibility, choice_tier), DEFAULT_WEIGHTS + normalize_weights, score_program/score_programs, fit score 0-1 (never admission probability)
- ml/clustering.py — workload_effort_score from docs_and_essays (essay 3.0, test 1.5, references 1.5, transcripts 1.0, CV 0.5, other 0.5, Verify Manually +1.0), lead_days_for (7 + 4*effort, capped 90), weekly buckets + DBSCAN (eps 7 days) bottleneck weeks, forecast_program/forecast_programs with risk tier bump in bottleneck weeks
- ml/feedback_reranker.py — Ridge (alpha 1.0) on shortlist/applied/submitted = 1 and skip = 0; maybe is neutral/unreviewed; unreviewed rows get base_fit + alpha*(preference-0.5); reports base_rank, feedback rank, rank_delta; inactive unless >= 2 positive and >= 2 negative labels
- ml/service.py — MLService.rescore_workspace, summary, rescore_confidence, evaluation; writes only fit_score, score_breakdown_json, risk_tier, recommended_start_date, rank_position via repository.update_workspace_program_ml
- ml/artifacts/ — real collected dataset (53 samples), trained model artifact, CV metrics JSON

scripts/
- scripts/collect_confidence_data.py — reads real candidate/rejected/saved URLs from scrape_jobs traces and programs, re-fetches with Scraper (robots + rate limits), labels by extractor outcome, adds stored real programs whose URL was not re-fetched; --dry-run/--limit; JSONL output

notebooks/
- notebooks/ml_evaluation.ipynb — real dataset stats, CV metrics table, confusion matrix, feature importance, ranker weight ablation (hybrid vs semantic-only vs structured-only), deadline risk forecast chart, feedback re-ranker status

config / deps
- app/config.py — ml_embedding_model, ml_artifacts_dir, ml_confidence_min_samples, ml_reranker_min_labels, ml_auto_rescore
- app/schemas.py — FitWeights, RescoreRequest
- db/repository.py — update_workspace_program_ml (can clear None ML fields), update_program_confidence
- agent/pipeline.py — classifies extraction confidence with trained model before save; rescores workspace after job (graceful warning if scoring fails); Pipeline accepts ml_service
- app/main.py — create_app accepts ml_service; PATCH user_status triggers feedback rescore; POST /api/workspaces/{id}/rescore, GET /api/workspaces/{id}/ml/summary, GET /api/workspaces/{id}/ml/evaluation, POST /api/workspaces/{id}/ml/confidence
- app/ui_streamlit.py — sheet columns fit_score, rank_position, rank_delta badges, risk_tier, recommended_start_date; sidebar weight sliders + feedback alpha + Recalculate scores; tabs Workspace / Deadline Risk (peak crunch chart, bottleneck weeks, per-program forecast) / ML Evaluation (CV metrics, confusion matrix, feature importance, weights, reclassify button)
- requirements.txt — numpy, scikit-learn, joblib, sentence-transformers, matplotlib, nbformat
- pyproject.toml — ruff excludes notebooks
- tests/test_api.py — injects MLService with fake embedder; tests/test_pipeline.py — disables auto rescore
- .env.example — ML settings documented

Slice 3 API Additions
- POST /api/workspaces/{id}/rescore {weights?, feedback_alpha?} -> summary (scored, weights, feedback details, risk_counts, weeks, bottleneck_weeks); 409 no profile, 422 bad weights/alpha, 503 ranker unavailable
- GET /api/workspaces/{id}/ml/summary -> default/current weights, risk_counts, weeks, bottleneck_weeks, program_count, confidence_model_available
- GET /api/workspaces/{id}/ml/evaluation -> real CV metrics JSON (samples, label_counts, cv_folds, selected_model, per-class P/R/F1, confusion matrix, feature importance), artifact status, default weights
- POST /api/workspaces/{id}/ml/confidence -> re-classify stored programs with the trained confidence model (updates programs confidence_label/confidence_score only)
- PATCH /api/workspaces/{id}/programs/{program_id} with user_status now re-runs rescore (updates rank_position and rank_delta; manual overrides, status and deadlines untouched)

Slice 3 Verification Results (run 2026-12-28, worktree slice-3-ml-modules-plan, .venv Python 3.13.5)
- Environment: .venv created; requirements installed (torch 2.16.0+cpu from PyTorch CPU index, sentence-transformers 6.3.0, scikit-learn 1.10.0, streamlit 1.69.0); real omowe.db copied from ~/omowe
- Real confidence dataset: 103 real URLs from job traces + stored programs; 45 re-fetched pages + 8 stored real programs not re-fetched = 53 labeled samples {High Confidence 11, Verify Manually 39, Stale Cycle 3}; DNS/SSL failures skipped, no synthetic rows
- python -m ml.train_confidence: 53 samples, StratifiedKFold 3 folds (min class 3); logistic_regression and hist_gradient_boosting both accuracy 1.0 / macro-F1 1.0; selected logistic_regression; confusion matrix [[11,0,0],[0,39,0],[0,0,3]]; feature importance top: evidence_verified 0.186, upcoming_deadline 0.178, deadline_in_past 0.123; artifact + metrics saved in ml/artifacts. Note: labels come from extractor outcomes, so CV is near-perfect and small-sample; treat as baseline
- Real workspace rescore (11 programs, workspace 5f9e884a): fit scores 0.410-0.691, ranks 1-11, risk_counts Low 9 / Moderate 2, bottleneck week 2027-09-27 (2 deadlines), recommended start dates computed; confidence re-score returned model probabilities ~0.84-0.92 for High Confidence and Stale Cycle kept
- API smoke (uvicorn 127.0.0.1:8000): GET /health 200; POST rescore with custom weights 200 (weights normalized, 11 scored); GET ml/summary 200 (7 weeks, 1 bottleneck, confidence_model_available True); GET ml/evaluation 200 (53 samples, logistic_regression, macro_f1 1.0); GET programs returns fit_score/rank_position/risk_tier/recommended_start_date
- Streamlit: server started 127.0.0.1:8501 HTTP 200; AppTest run with real workspace shows tabs Workspace / Deadline Risk / ML Evaluation, 8 dataframes, 0 exceptions, 0 errors, 0 warnings (not visually reviewed in a browser)
- notebooks/ml_evaluation.ipynb: all code cells executed against real dataset and omowe.db without errors (nbformat valid; matplotlib Agg)
- ruff check .: All checks passed
- pytest -q: 59 passed

Next Slice Instructions

Start Slice 4 — Change Detection, Exports, Email Digests & Deployment.
1. Build agent/differ.py: normalized snapshot hashing and change_events diff logging when deadlines, cycle status, funding, or requirements change; keep manual overrides and user_status untouched.
2. Build exports/spreadsheet.py: multi-tab .xlsx (Programs, Deadlines & Risk, Essay & Docs Checklist, Change Log) + .csv + optional Google Sheets sync. Include fit_score, score_breakdown, risk_tier, recommended_start_date, confidence fields.
3. Build exports/calendar_ics.py: .ics for Admission, Funding, Priority and Recommended Start dates with 30/14/3-day VALARM triggers.
4. Build exports/digest.py: HTML digest renderer + Gmail SMTP sender (smtplib STARTTLS port 587 only; no Brevo/Resend); verify email ownership before sending; daily/bidaily/weekly frequencies; bottleneck week and risk highlights from ml/clustering.py.
5. Build scripts/run_change_monitor.py and scripts/run_scheduled_digest.py (both support --dry-run) and .github/workflows/scheduler.yml.
6. Final verification: run real deep scrapes for personal profiles, test incognito accessibility, confirm .xlsx/.ics downloads and digest preview, and prepare Festivity with Data submission copy & test instructions.
Rules to keep: get_settings() only, no dummy data in app code/DB, keep agent/, ml/, exports/, db/ free of Streamlit imports, keep manual overrides and user_status intact, never overwrite evidence-grounded deadlines with model output, never output fabricated admission probabilities.
