# Contributing & Architecture Guide

This guide covers the full system for developers and AI agents. For agent rules, see AGENTS.md. For persistent decisions, see AGENT_MEMORY.md.

---

## Why This Exists

Yash Daga (AI Engineer, 1.3 YOE, Bengaluru) built this pipeline to apply to 1-2 YOE software roles at scale while working full-time. Manual applications are slow — this automates the repeatable parts while keeping humans in the loop for anything needing judgment.

**Goals:**
- Apply to 10-15 quality jobs per day in under 5 minutes active time
- Fill every standard field accurately from profile data
- Generate real narrative answers for open-ended questions
- Never submit wrong or sensitive information

---

## System Architecture

### Data Flow

```
Tavily Search API + Manual CSV Upload
        |
        v
raw_jobs.csv
        |
        v
pipeline/normalize.py
  - URL canonicalization
  - Deduplication (URL + title fuzzy)
  - 2-stage fit scoring (deterministic + AI)
  - Experience filter (1-2 YOE only)
  - India/Remote filter
        |
        v
ready_to_apply_queue.md (up to 80 jobs, ranked by score)
        |
        v
pipeline/browser.py -- BrowserAutomation
  - Chrome launch (dedicated profile, stealth JS)
  - Per-job: navigate -> detect -> click Apply -> fill form -> upload -> submit
  - Stall detection (prevents infinite loops)
  - Platform adapters (Naukri, Wellfound, Workday, Workable, Ashby, Lever)
  - Tab management (keep failed tabs open for manual review)
        |
    +---+---+---+
    |       |   |
    v       v   v
tracker  SQLite  RESULT status
.md      WAL db  (submitted/needs-input/blocked/skipped)
```

### 2-Stage Scorer

**Stage 1 - Deterministic pre-filter (0 tokens, instant):**
- Excludes: LinkedIn, expired, senior/lead titles, 3+ YOE requirements
- Boosts: target role keywords, India/Remote, 1-2 YOE experience

**Stage 2 - Parallel AI scoring (gemini-3.5-flash-lite):**
- Evaluates fit score 0-100 based on role, stack, and location
- Runs in parallel batches (default batch_size=5)
- Only runs if Stage 1 does not immediately exclude

---

## Core Module Reference

### pipeline/browser.py (~3500 lines)
The largest and most complex file. Key functions:

- `BrowserAutomation.__init__`: Init with config, form_filler, resume path, keep_tabs_limit
- `_ensure_browser()`: Launch Chrome if not running; auto-clears crash state
- `apply_to_job(job)`: Main entry point for a single application
- `_complete_standard_application_flow()`: Multi-step form fill loop (max 5 steps)
- `_fill_form(page, job)`: Scan and fill all visible inputs/textareas
- `_fast_batch_fill_js(page)`: Instant single-pass JS DOM injection for standard fields
- `_upload_resume(page)`: Multi-frame file input detection and upload
- `_try_submit(page)`: Find and click Submit/Apply button
- `_detect_blocking(page)`: CAPTCHA / bot detection
- `_detect_login_required(page)`: Login wall detection
- `_click_intermediate_application_action(page)`: Click Next/Continue wizard buttons
- `_complete_naukri_flow(page, job)`: Naukri-specific adapter
- `_complete_wellfound_flow(page, job)`: Wellfound-specific adapter
- `_complete_workday_flow(page, job)`: Workday-specific adapter
- `close(force=False)`: Graceful shutdown; keeps Chrome open if review tabs exist

**Speed optimizations:**
- `_fast_route_interceptor`: Blocks images, fonts, media, 18+ tracker domains
- `_STEALTH_JS`: Hides navigator.webdriver, fakes plugins/languages
- `_wait_for_application_ui`: 6s DC + 4s NI cap; 0.8s sleep (not 12s/2.5s)
- `_clear_crash_state()`: Resets Chrome Preferences before each launch

### pipeline/form_filler.py
Key constants:
- `SENSITIVE_PATTERNS`: Regex list of fields that must never be auto-filled
- `LONG_ANSWER_PATTERNS`: Regex patterns for open-ended narrative questions
- `FIELD_PATTERNS`: Dict of field_key to list of label patterns
- `SEARCH_BAR_PATTERNS`: Labels excluded from AI generation

Key functions:
- `match_field(label, profile)`: Returns (field_key, value) or (None, None)
- `_looks_like_long_answer_prompt(label)`: Returns bool
- `generate_answer(question, job, profile)`: Returns AI-drafted narrative string

### pipeline/ai_clients.py
- `GeminiClient.generate(prompt, system_prompt=None)`: Returns str
- `OpenAIClient.generate(prompt, system_prompt=None)`: Returns str
- `ModelRouter`: Routes scoring to Gemini, drafting to OpenAI with fallback
- `select_choice(options, prompt)`: Returns int; used for dropdown selection

### pipeline/chrome_profiles.py
- `get_launch_args()`: Returns dict with executable_path, user_data_dir, args
- `_clear_crash_state(data_dir, profile_dir)`: Patches Preferences before Chrome launch
- Args include: --disable-blink-features=AutomationControlled, --no-first-run, --disable-restore-session-state

### pipeline/models.py
Core Pydantic models:
- `Job`: title, company, url, platform, score, experience_required, location
- `ApplicationResult`: job, status (JobStatus enum), error_reason, confirmation_url
- `ProfileDetails`: All candidate fields (name, email, phone, uni, degree, etc.)
- `Platform`: Enum of all supported ATS platforms

### pipeline/config.py
All configuration loaded from .env via load_config(). Returns Config with:
- `config.ai` (AIConfig): API keys, model names
- `config.browser` (BrowserConfig): Chrome paths
- `config.pipeline` (PipelineConfig): caps, delays, limits

---

## Adding a New ATS Platform Adapter

1. Add the platform to Platform enum in pipeline/models.py
2. Add URL detection in pipeline/discovery.py
3. Add normalization mapping in pipeline/normalize.py
4. Add `_is_{platform}_job(page, job)` detector in pipeline/browser.py
5. Add `_complete_{platform}_flow(page, job)` adapter in pipeline/browser.py
6. Wire into apply_to_job() before the standard flow
7. Add tests in tests/

---

## Adding New Field Patterns

In pipeline/form_filler.py, add to FIELD_PATTERNS dict:

```python
FIELD_PATTERNS = {
    "my_new_field": [
        "new label pattern",
        "alternative label",
    ],
}
```

Then add the corresponding attribute to ProfileDetails in models.py.

---

## Testing

```bash
# Run all 67 tests
./venv/bin/python -m unittest discover tests

# Run specific file
./venv/bin/python -m unittest tests.test_form_filler

# Run specific test
./venv/bin/python -m unittest tests.test_form_filler.TestFormFiller.test_sensitive_field
```

What IS tested:
- AI clients (mocked)
- Form field matching and sensitive field detection
- Browser route interceptor (resource blocking)
- Scoring logic
- Answer learner / SQLite memory
- Dashboard API endpoints
- Discovery URL validation
- Pipeline config loading

What is NOT unit tested:
- Actual browser navigation (use --verify-browser-only for this)
- Real AI API calls (mocked in tests)
- Real Chrome profile launch

---

## Dashboard (dashboard/app.py)

FastAPI server on port 5173. Key endpoints:

- GET  /api/status     Live stats from SQLite
- GET  /api/jobs       All jobs from pipeline.db
- GET  /api/queue      Ready queue contents
- POST /api/discover   Trigger discovery
- POST /api/normalize  Trigger normalization
- GET  /api/answers    List all learned answers
- POST /api/answers    Add new answer
- DEL  /api/answers/id Delete answer
- POST /api/upload     Upload CSV/Excel job list
- GET  /api/export     Download pipeline data as Excel

Security: CORS locked to localhost, security headers, 15MB upload cap, concurrency lock.

---

## Common Failure Patterns

### "Application form did not progress"
Standard flow ran 5 steps, no URL change, no fields filled. Usually means:
- Page requires login (Cutshort, Careers-page.com)
- Form is inside shadow DOM / custom web component
- CAPTCHA was not detected properly

Fix: Check the kept tab manually, log in if needed, then submit.

### "Form filled - manual review and submit required"
Fields were filled but submit returned error (no confirmation phrase detected). Common on:
- Ashby (tab-based navigation)
- Multi-step forms where Next opens a new view

Fix: Check the kept tab, verify all fields, click Submit manually.

### "Resume upload failed"
File input not found or inside an uncrawled iframe.
Fix: Check _upload_resume() in browser.py, add ATS-specific iframe selector.

### Score 0 for all jobs
All discovered jobs fail the deterministic pre-filter. Common causes:
- All discovered jobs are senior-level
- All URLs are LinkedIn or other excluded domains

Fix: Run python -m cli.status to see queue state, then run discover again.

---

## Security Checklist for New Features

Before any change, verify:
- No new fields bypass SENSITIVE_PATTERNS detection
- No LinkedIn URLs introduced into any queue or browser navigation
- Any new AI calls use PII-masked inputs (no raw email/phone)
- Any new SQLite operations use context managers
- All new code has corresponding unit tests
- ./venv/bin/python -m unittest discover tests passes 100%

---

*Last updated: 2026-08-22. See AGENTS.md for agent rules and AGENT_MEMORY.md for operational history.*
