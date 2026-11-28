# 🧠 Agent Memory & Operational Reference

This document serves as the authoritative operational manual for AI coding agents and human developers working on the **Job Application Pipeline**.

---

## 1. System Architecture & Workflow

The pipeline operates in 4 synchronized phases:

```
[Discovery]      ──> [Normalize & Score] ──> [Ready Queue]       ──> [Browser Runner]
cli.discover         cli.normalize            ready_to_apply_queue    cli.apply
Tavily Search API    2-Stage Scorer           pipeline.db (WAL)       Playwright CDP
(1-3 YOE Target)     (0-Token Fast-Filter)                            (Single-Pass JS DOM)
                                                                           │
                                                                           ▼
[Answer Memory]  <── [Web Dashboard]     <── [FastAPI Backend]   <── [Application Tracker]
cli.learn / API      http://127.0.0.1:5173   _PIPELINE_LOCK          application_tracker.md
job_answer_bank.md   Answer Memory UI        Security Headers        pipeline.db
```

---

## 2. Directory Structure

```text
job-application-pipeline-task1/
├── cli/
│   ├── apply.py               # CLI runner for browser application submissions (--cap, --keep-tabs, --no-pause)
│   ├── check.py               # System readiness & diagnostic check (22+ tests)
│   ├── discover.py            # Experience-constrained job discovery (--min-exp, --max-exp, --target)
│   ├── learn.py               # Interactive/CLI answer learning memory (--question, --answer, --list)
│   ├── normalize.py           # Deduplication and scoring entry point (--india-only)
│   ├── run_daily.py           # End-to-end sequential runner (Discover -> Normalize -> Apply)
│   └── status.py              # CLI state and disk manifest summary
├── pipeline/
│   ├── ai_clients.py          # Gemini & OpenAI clients, ModelRouter, fallback routing, select_choice
│   ├── answer_learner.py      # Self-learning Q&A memory engine (SQLite + job_answer_bank.md)
│   ├── browser.py             # Playwright engine: single-pass JS DOM fill, asset blocker, tab pipelining, HUD
│   ├── config.py              # Configuration parser with key validation and PipelineLogFormatter
│   ├── db.py                  # SQLite WAL database management & streaming openpyxl Excel exporter
│   ├── discovery.py           # Tavily search query generator, experience filter, URL scheme validators
│   ├── form_filler.py         # Deterministic matcher, sensitive field blocker, PII masking, AI draft fallback
│   ├── models.py              # Pydantic models (Job, ApplicationResult, ProfileDetails) with string bounds
│   ├── normalize.py           # URL canonicalization, deduplication, and ready queue builder
│   ├── run_logger.py          # Clean, high-readability terminal logger singleton (rlog)
│   ├── scorer.py              # Two-stage token-efficient scorer (deterministic pre-filter + parallel AI)
│   └── tracker.py             # TrackerManager for application_tracker.md
├── dashboard/
│   ├── app.py                 # FastAPI server (CORS lockdown, security headers, upload caps, concurrency lock)
│   ├── index.html             # Dashboard UI template (Metric cards, Discovery, Upload, Answer Memory, Config)
│   └── static/
│       ├── app.js             # Client-side state manager, Answer Memory CRUD, live polling
│       └── styles.css         # Dark mode dashboard styling
├── job_pipeline/
│   ├── pipeline.db            # SQLite WAL database (synchronized 1:1 with markdown manifests)
│   ├── raw_jobs.csv           # Raw scraped job listings
│   ├── deduped_jobs.csv       # Cleaned, scored job listings
│   ├── ready_to_apply_queue.md# Ranked queue of jobs ready for automated submission
│   ├── manual_apply_queue.md  # Handoff queue for blocked applications
│   └── results/               # Failure screenshots and run logs
├── job_materials/
│   ├── application_tracker.md # Official tracker of Submitted and Blocked applications
│   ├── job_answer_bank.md     # Base Q&A bank and learned screening answers
│   ├── profile_details.md     # Candidate profile data and work authorization
│   ├── target_preferences.md  # Fit scoring criteria
│   └── Yash_Daga_Resume.pdf   # Primary resume PDF file for uploads
├── tests/                     # 63 automated unit tests
└── sources/                   # Read-only synced project context (DO NOT EDIT)
```

---

## 3. Strict Development Rules for Agents

1. **Sources Directory is Read-Only**: NEVER modify, rename, move, or delete any file in `sources/`.
2. **Virtual Environment Interpreter**: Always use `./venv/bin/python` for executing CLI scripts and running tests.
3. **LinkedIn Exclusion**: NEVER allow LinkedIn URLs into discovery, normalization, ready queue, or browser navigation.
4. **Anti-Phishing & Sensitive Field Lock**: Form filling must NEVER auto-fill financial fields (Credit Cards, Bank Accounts, CVV) or national IDs (SSN, Aadhaar, PAN Card). Return `__SENSITIVE__` for manual review.
5. **PII Masking**: Always mask email (`_mask_email`) and phone (`_mask_phone`) before sending prompts to external AI APIs.
6. **SQLite Connection Hygiene**: Ensure SQLite database connections are wrapped in context managers (`with get_db_connection() as conn:`) to prevent connection leaks.
7. **Verification Requirement**: After making changes, ALWAYS run `./venv/bin/python -m unittest discover -s tests` and `./venv/bin/python -m cli.check` to guarantee 100% test passing.

---

## 4. Candidate Profile & Key Application Answers

- **Candidate Name**: Yash Daga
- **Email**: dagayash7@gmail.com
- **Phone**: +91 9535417493 (Country code: +91)
- **Current Location / City**: Bengaluru, Karnataka, India (Select "Bengaluru" / "Bengaluru, Karnataka, India" from autocomplete dropdowns)
- **College / University**: Vellore Institute of Technology (VIT)
- **Highest Educational Qualification / Degree**: B.Tech Computer Science and Engineering (2024)
- **Total Experience**: 1.3 years (Roles: Software Developer, Full Stack Developer, Frontend, Backend, React, Next.js, Python, AI Engineer)
- **Notice Period**: 0 days (Immediate)
- **Current CTC (INR)**: 4 LPA (400000)
- **Expected CTC (INR)**: 7 LPA (700000)
- **Expected Annual Salary (USD)**: 50,000 USD (50000)
- **LinkedIn**: https://linkedin.com/in/yashdaga17/
- **GitHub**: https://github.com/YashDaga17
- **Portfolio**: https://yashdaga17.github.io/Portfolio/

---

## 5. Architecture Fixes & Behaviour Rules (from fix.md)

### 5.1 Tab Management & Browser Preservation

- **Single-Tab Sequential Flow** (DO NOT reintroduce concurrent pre-loading):
  - Each job is processed strictly one-at-a-time. No background `preload_task` running in parallel.
  - Sequence: Tab opens → form filled & resume uploaded → if safe to submit, auto-submits → if blocked/needs review, tab is **kept open** with review HUD → pipeline moves to next job in a fresh tab.
  - **Never close or refresh a previously kept review tab.**
- **Chrome Context Persistence on Exit/Pause**:
  - `BrowserAutomation.close(force=False)` must NOT kill Chrome if review tabs are open (`len(self._kept_pages) > 0`).
  - Pressing ENTER or Ctrl+C must never destroy open application tabs in Chrome.

### 5.2 Form Filling Precision Rules

- **University / College**: Match `school`, `college`, `university`, `institute`, `alma mater`, Greenhouse IDs (`school--1`, `input[id*="school"]`). After typing "Vellore Institute of Technology", auto-click the autocomplete suggestion (`li:has-text("Vellore")`, `[role="option"]`), or ArrowDown + Enter.
- **Degree / Discipline**: Match `Degree*`, `degree`, `major`, `discipline`, `field of study`, `education level`. Fill `Bachelor's Degree` / `B.Tech` / `Computer Science`.
- **Phone & Country Code**: Select `India (+91)` from country code dropdowns; fill `9535417493` into number field.
- **LinkedIn / Portfolio / Professional Profile URL**: Match `Professional Profile URL`, `profile url`, `social profile`, Greenhouse question IDs. Fill `https://linkedin.com/in/yashdaga17/` and `https://yashdaga17.github.io/Portfolio/`.
- **Fast Batch JS Fill**: `_fast_batch_fill_js` must inject `first_name`, `last_name`, `university`, `degree`, `graduation_year`, `current_city`, `current_location` instantly across all frames including `<iframe>` elements.

### 5.3 Descriptive / Open-Ended Questions (CRITICAL)

- **NEVER fill a textarea or open-ended question with "Yes", "No", "True", "False" or any single-word boolean.**
- When the question contains: `describe`, `why`, `tell us`, `in 2-3 sentences`, `exact role`, `challenge`, `project`, `explain`, `share an example` → route to `FormFiller.generate_answer()`.
- `generate_answer()` must synthesize a 100–150 word first-person ("I") narrative from the candidate's actual projects:
  - *Sutra AI*: Python, Docker, LangChain, Gemini, Langfuse, FastAPI — AI request processing pipeline with pre-validation filters, batching, and relevance routing.
  - *Elanco*: Next.js, TypeScript, React, Tailwind CSS — SKU components, commerce API integrations, pagination, Azure AppInsights logging.
  - *Hackathons/Residency*: FastAPI, Supabase, Firebase, Gemini API, Mistral OCR — AI products built under tight timelines.

### 5.4 Resume Upload Rules

- `_upload_resume` must traverse all frames (`roots = [page] + page.frames`) to find hidden/iframe file inputs.
- Dispatch native React/Vue/Angular `change` and `input` events after setting files.
- Fallback: click custom upload buttons (`button:has-text("Attach")`, `label[for*="resume"]`) via `expect_file_chooser`.

### 5.5 Form Submission Rules

- **Submit before retrying intermediate clicks**: if fields are filled, try final submit button first (`button#submit_app`, `button:has-text("Submit Application")`, `input[type="submit"]`).
- Prevents looping in 8-step apply cycles on validation errors.
- Confirmation requires explicit phrases: `"application submitted"`, `"thank you for applying"`, `"application received"` — no false positives.

### 5.6 Role & Experience Targeting (1-3 YOE Target)

- **Allowed ranges**: 0-1, 1, 1-2, 1-3, 0-2, 0-3, 2, 2-3 YOE, Junior, Entry Level, Associate, SDE-1, SDE-I, Intern, Graduate, Early Career.
- **Excluded titles & seniority**: `senior`, `sr.`, `principal`, `lead`, `architect`, `staff`, `manager`, `director`, `vp`, `head of`, `tech lead`, `team lead`, `sde-ii`, `sde-iii`, `engineer-2`, `developer-2`, `developer-3`, `l2-l9`, `ic2-ic9`.
- **Excluded experience numbers & ranges**: `3+ years`, `4+ years`, `5+ years`, `6+ years`, `8+ years`, `10+ years`, `3-6 years`, `4-8 years`, `5-10 years`, `6-11 years`, `7-12 years`, `min 3+ years`, `at least 3+ years`.
- **URL slug filtering**: Any URL containing `-3-to-6-years-`, `-6-to-11-years-`, `-4-to-8-years-`, `-senior-`, `-lead-`, `-principal-` is rejected immediately during discovery and normalization.
- **Target roles**: Software Developer, Full Stack Developer, Frontend, Backend, React, Next.js, Python, AI Engineer.

### 5.7 Strict India Location Filtering (`is_india_job`)

- **Native Indian Platforms**: Naukri, Cutshort, Instahyre, Hirist, IIMJobs are 100% Indian jobs.
- **Word-Boundary Matching**: Must use `\bindia\b` (never substring `india`) to prevent "Indiana, United States" or "Indianapolis" from matching India.
- **Explicit India Hubs**: Bengaluru, Bangalore, Hyderabad, Pune, Mumbai, Delhi, NCR, Gurugram, Gurgaon, Noida, Chennai, Kolkata, Ahmedabad, Kochi, Jaipur, Chandigarh, Coimbatore, Indore, Goa, Kerala, Karnataka, Maharashtra, etc.
- **Foreign Exclusions**: US states/cities, Canada, UK, Europe, Australia, Brazil, Singapore, EMEA, LATAM, US Timezones, W2 only, US Citizen requirements are strictly rejected unless an explicit India office/hub is specified.
- **No Vague Global Postings**: Blank location or generic "Remote" on overseas ATS (Ashby, Greenhouse, Lever, Workable) without an explicit India mention is rejected in India-only mode.

### 5.8 Speed & UI Rules (Non-Intrusive Background Execution)

- **No OS Focus Stealing / No Desktop Space Switching**: Never call `page.bring_to_front()` during the automated pipeline execution. Playwright interacts directly with DOM via CDP without requiring OS window focus.
- **Background Chrome Launch Flags**: Chrome is launched with `--disable-background-timer-throttling`, `--disable-backgrounding-occluded-windows`, `--disable-renderer-backgrounding`, and `--no-focus-on-load` so it runs silently in the background while the developer works in another window or desktop space. (Note: do NOT pass `--silent-launch` as it blocks Playwright CDP initialization).
- **Headless Mode Support**: `python -m cli.apply --headless` or `HEADLESS=true` in `.env` runs zero-window background execution.
- **No Review HUD header / floating banners** — do not inject `#agy-review-hud` into browser tabs.
- **Workable ATS**: Switch from OVERVIEW to APPLICATION tab via `[data-ui="overview-apply-btn"]` or `a:has-text("APPLICATION")`.
- **No AI generation on search bars**: Exclude search inputs, directory filter inputs, and newsletter boxes from AI answer generation.
- **No 60-second CAPTCHA freeze**: On CAPTCHA/bot/login detection, mark tab for manual review and proceed immediately without pausing or freezing the run.
- **Application delay**: 2 seconds between submitted applications, 0 seconds if skipped/blocked.

### 5.9 Cutshort Flow & Recruiter Pitch Message
- For all Cutshort (`cutshort.io`) applications, use the dedicated Cutshort flow and automatically inject the candidate pitch message:
  ```text
  Hi 

  I'm a Full Stack Developer with a strong focus on AI integrations and cloud-native applications. I love taking complex technical problems and turning them into seamless, production-ready products. Most recently, I won a Google Cloud hackathon by building a vision-based AI platform from scratch, and I'm very comfortable navigating the entire stack to ship features quickly.

  I’m looking to join a fast-paced, builder-centric startup where I can take true ownership of the product and drive real impact. I’d love to chat about the engineering challenges your team is currently tackling and see if my background aligns with what you're building!

  Best,
  Yash Daga
  ```
- Click the "Send Message" / "Send Application" button to submit the application on Cutshort.

---

## 6. AI Model Configuration

- **Scoring Model**: `gemini-3.5-flash-lite` (active, free-tier, high-quota)
- **Drafting Model**: `gpt-4o` (OpenAI, for long narrative answer generation)
- **Deprecated / Removed** (never re-add): `gemini-2.5-flash`, `gemini-2.0-flash`, `gemini-1.5-flash`, `gemini-2.5-pro`, `gemini-1.5-pro`, `gemini-2.0-flash-lite` — all return 404 NOT_FOUND for new requests.
- `GeminiClient.generate()` supports `system_prompt` kwarg via `system_instruction` in the config dict.
