# 🤖 Agent Guide — Job Application Pipeline

> **READ THIS FIRST.** This file is the authoritative instruction set for any AI agent (Antigravity, Claude, GPT-4, Gemini, etc.) working on this repository. Every rule here is backed by a reason. Do not skip sections.

---

## 0. What Is This Project?

This is **Yash Daga's personal job-application automation pipeline**. It is a single-developer project, not a product. The goal is to automatically discover, score, and apply to 1–2 YOE software engineering roles in India / Remote while Yash is also working full-time.

**Core flow (4 stages):**
```
Discover → Normalize & Score → Ready Queue → Browser Apply
```

- **Candidate**: Yash Daga, AI Engineer @ Sutra AI, 1.3 YOE, Bengaluru
- **Target roles**: Software Developer, Full Stack, Frontend, Backend, React, Next.js, Python, AI Engineer — all at 1–2 YOE level
- **Target salary**: ₹7 LPA / $50,000 USD
- **Platforms**: Ashby, Lever, Greenhouse, Workable, Naukri, Cutshort, Wellfound, Workday, Oracle HCM

---

## 1. Absolute Rules (Never Break These)

| # | Rule | Why |
|---|------|-----|
| 1 | **`sources/` is read-only** | Synced from ChatGPT project; may be overwritten |
| 2 | **Never auto-fill financial or national ID fields** | Anti-phishing — return `__SENSITIVE__` |
| 3 | **Never allow LinkedIn into discovery, queue, or browser** | Protects account from scraping ban |
| 4 | **Never answer open-ended questions with "Yes"/"No"** | Must write real 100–150 word narratives |
| 5 | **Always use `./venv/bin/python`** | Never `python` or `python3` directly |
| 6 | **Run tests after every code change** | `./venv/bin/python -m unittest discover tests` |
| 7 | **Never re-add deprecated AI models** | See §5 for model list |
| 8 | **Never kill Chrome if review tabs are open** | `BrowserAutomation.close(force=False)` |
| 9 | **Mask PII before sending to LLMs** | `_mask_email`, `_mask_phone` in form_filler.py |
| 10 | **Wrap all SQLite connections in context managers** | Prevents ResourceWarning leaks |

---

## 2. Candidate Profile (Fill Forms From This)

```
Name:          Yash Daga
Email:         dagayash7@gmail.com
Phone:         +91 9535417493
City/Location: Bengaluru, Karnataka, India
University:    Vellore Institute of Technology (VIT)
Degree:        B.Tech Computer Science and Engineering (2024)
Experience:    1.3 years
Notice period: 0 days (Immediate joiner)
Current CTC:   4 LPA (400000 INR)
Expected CTC:  7 LPA (700000 INR)
Expected USD:  $50,000 / year
LinkedIn:      https://linkedin.com/in/yashdaga17/
GitHub:        https://github.com/YashDaga17
Portfolio:     https://yashdaga17.github.io/Portfolio/
```

### Work Experience
| Company | Role | Stack |
|---------|------|-------|
| Sutra AI | AI Engineer | Python, Docker, LangChain, Gemini, Langfuse, FastAPI |
| Elanco | Software Developer (Freelance) | Next.js, TypeScript, React, Tailwind, Azure AppInsights |
| Hackathons/Residency | Builder | FastAPI, Supabase, Firebase, Gemini API, Mistral OCR |

### Writing Narrative Answers
When a form has a **textarea / open-ended question** (describe, why, challenge, project, fit, tell us):
- Detect via `_looks_like_long_answer_prompt()` in `pipeline/form_filler.py`
- Route to `generate_answer()` → AI draft using `gpt-4o`
- Must be **100–150 words, first-person ("I"), specific to Yash's actual work**
- Reference real stack: LangChain, FastAPI, Docker, Next.js, TypeScript, etc.
- **NEVER write "Yes", "No", "True", "False" in a textarea**

---

## 3. Project Directory Map

```
job-application-pipeline-task1/
│
├── cli/                        ← User-facing CLI entry points
│   ├── apply.py                   python -m cli.apply [--cap N] [--keep-tabs N]
│   ├── check.py                   python -m cli.check  (22+ system diagnostics)
│   ├── discover.py                python -m cli.discover [--target N] [--min-exp 1] [--max-exp 3]
│   ├── learn.py                   python -m cli.learn [--question Q] [--answer A] [--list]
│   ├── normalize.py               python -m cli.normalize [--india-only]
│   ├── run_daily.py               python -m cli.run_daily [--apply]
│   └── status.py                  python -m cli.status
│
├── pipeline/                   ← Core business logic
│   ├── ai_clients.py              Gemini + OpenAI clients, ModelRouter, select_choice
│   ├── answer_learner.py          Self-learning Q&A SQLite + markdown memory
│   ├── browser.py                 Playwright engine — largest file (~3500 lines)
│   ├── chrome_profiles.py         macOS Chrome profile detection + stealth JS injection
│   ├── config.py                  .env loader, all config dataclasses
│   ├── db.py                      SQLite WAL database + Excel exporter
│   ├── discovery.py               Tavily search, URL validation, experience filter
│   ├── form_filler.py             Deterministic field matcher + AI narrative fallback
│   ├── models.py                  Pydantic: Job, ApplicationResult, ProfileDetails, Platform
│   ├── normalize.py               Deduplication, scoring, ready queue builder
│   ├── queue_state.py             Queue file reader/writer
│   ├── run_logger.py              Terminal logger singleton (rlog)
│   ├── scorer.py                  2-stage scorer (fast deterministic + parallel AI)
│   └── tracker.py                 application_tracker.md manager
│
├── dashboard/                  ← FastAPI web dashboard (port 5173)
│   ├── app.py                     FastAPI server (CORS, security headers, upload cap)
│   ├── index.html                 Dark-mode SPA UI
│   └── static/
│       ├── app.js                 Client-side state, Answer Memory CRUD, polling
│       └── styles.css             Dashboard styling
│
├── job_materials/              ← Candidate data files (edit carefully)
│   ├── application_tracker.md     Submitted & Blocked jobs tracker
│   ├── job_answer_bank.md         Base Q&A + learned answers
│   ├── profile_details.md         Candidate profile data
│   ├── target_preferences.md      Fit scoring criteria
│   └── Yash_Daga_Resume.pdf       Resume uploaded to every application
│
├── job_pipeline/               ← Runtime data (auto-generated, do not hand-edit)
│   ├── pipeline.db                SQLite WAL database
│   ├── raw_jobs.csv               Raw scraped listings
│   ├── deduped_jobs.csv           Cleaned & scored listings
│   ├── ready_to_apply_queue.md    Ranked apply queue (80 jobs max)
│   ├── manual_apply_queue.md      Blocked/manual handoff queue
│   └── results/                   Failure screenshots, run logs
│
├── tests/                      ← 67 unit tests (must be 100% green)
├── sources/                    ← READ-ONLY. Synced from ChatGPT project
├── .env                        ← API keys + config (never commit)
├── .env.example                ← Template for new setups
├── AGENTS.md                   ← This file — agent operating manual
├── AGENT_MEMORY.md             ← Persistent memory: all rules, decisions, fixes
└── CONTRIBUTING.md             ← Full architecture + developer guide
```

---

## 4. Environment Variables (`.env`)

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `GEMINI_API_KEY` | Yes | — | Gemini API for scoring (`gemini-3.5-flash-lite`) |
| `OPENAI_API_KEY` | Yes | — | OpenAI API for drafting (`gpt-4o`) |
| `TAVILY_API_KEY` | Yes | — | Job discovery search engine |
| `APPLY_DELAY_SECONDS` | No | `2` | Seconds between submitted applications |
| `DAILY_SUBMIT_CAP` | No | `15` | Max applications per run |
| `KEEP_TABS_LIMIT` | No | `5` | Max browser tabs kept for manual review |
| `SCORING_MODEL` | No | `gemini-3.5-flash-lite` | AI scoring model |
| `DRAFTING_MODEL` | No | `gpt-4o` | AI narrative drafting model |
| `AI_CALL_LIMIT` | No | `200` | Max AI API calls per session |
| `CHROME_EXECUTABLE_PATH` | No | auto | Override Chrome binary path |

---

## 5. AI Model Configuration

### Active Models
| Purpose | Model | Provider |
|---------|-------|----------|
| Scoring / routing | `gemini-3.5-flash-lite` | Google Gemini |
| Long-form answer drafting | `gpt-4o` | OpenAI |

### Deprecated Models (NEVER RE-ADD — all return 404 errors)
`gemini-2.5-flash`, `gemini-2.0-flash`, `gemini-1.5-flash`, `gemini-2.5-pro`, `gemini-1.5-pro`, `gemini-2.0-flash-lite`

---

## 6. Browser Automation Rules

### Chrome Profile
- Dedicated isolated profile at `~/.job_pipeline_chrome_data/Default` (not your personal Chrome)
- Profile crash state auto-cleared before each launch via `_clear_crash_state()`
- Do NOT pass `--no-sandbox` — causes "something went wrong" popup on macOS

### Tab & Window Management (Non-Intrusive Background Execution)
- **Zero macOS Desktop Space Switching / Focus Stealing**: Never call `page.bring_to_front()` during the automated pipeline execution. Playwright interacts directly with DOM via CDP without requiring OS window focus.
- **Background Chrome Launch Flags**: Chrome is launched with `--disable-background-timer-throttling`, `--disable-backgrounding-occluded-windows`, `--disable-renderer-backgrounding`, and `--no-focus-on-load` so it runs silently in the background while the developer works in another window or desktop space. (Note: do NOT pass `--silent-launch` as it prevents Playwright from connecting to Chrome on macOS).
- **Headless Mode Support**: `python -m cli.apply --headless` or `HEADLESS=true` in `.env` runs zero-window background execution.
- **Single-tab sequential**: one job processed at a time
- Failed/blocked tabs kept open for manual review — never auto-closed
- `Ctrl+C` or ENTER at review prompt **never kills Chrome** if tabs are open

### Stall Detection (prevents 8-step loops)
- Tracks `prev_url` + `stall_count` each apply attempt
- Same URL + 0 new fields filled for 2 consecutive steps → immediately `needs-input`
- Submit fails + URL unchanged → immediately hand off, don't retry

### Platform Adapters
| Platform | Handling |
|----------|---------|
| Cutshort | Dedicated `_complete_cutshort_flow()` with auto-injected custom recruiter pitch message & Send Message |
| Workable | Switch OVERVIEW → APPLICATION tab before form fill |
| Naukri | Dedicated `_complete_naukri_flow()` |
| Wellfound | Dedicated `_complete_wellfound_flow()` |
| Workday | Dedicated `_complete_workday_flow()` |

### Intermediate Button Safelist (clicks allowed)
APPLICATION, Apply for this job, Apply Now, Apply Manually, Apply with Resume,
Start Application, Continue, Next, Save and Continue, Proceed, Review

> **Do NOT add**: Register, Create Account, Create Profile — these click login-wall signup buttons

---

## 7. Form Filling Decision Tree

```
For each visible input / textarea on the page:
  1. Sensitive? (SSN, credit card, bank, Aadhaar, PAN) → return __SENSITIVE__, skip
  2. Search bar or newsletter field? → skip
  3. Boolean? (Yes/No radio or dropdown) → fill from profile bool map
  4. Long-answer prompt? (describe, why, challenge, project, tell us, explain)
     → route to generate_answer() → gpt-4o draft (100-150 words, first-person)
  5. Profile field match? → fill from ProfileDetails values
  6. No match → skip (log "no profile match")
```

### Key Field Patterns
| Field | Matched Labels / Selectors |
|-------|---------------------------|
| university | school, college, university, institute, alma mater |
| degree | degree, major, discipline, field of study, education level |
| phone | phone, mobile, contact number, telephone |
| country_code | country code, dial code (→ selects India +91) |
| linkedin | linkedin, professional profile url, social profile |
| portfolio | portfolio, personal website, github |
| city | city, location, current city, where are you based |
| experience | years of experience, total experience |
| notice | notice period, availability, start date |
| salary | expected salary, expected CTC, compensation |

---

## 8. Role & Experience Targeting

### Target (include)
Software Developer · Full Stack · Frontend · Backend · React · Next.js · Python · AI Engineer (1–2 YOE)

### Excluded (filter out at discovery + normalize stage)
- **Seniority**: senior, sr., lead, principal, architect, staff, manager, head, director, VP
- **Level suffixes**: SDE-II, Engineer II/III, Developer 2/3/4
- **Experience requirements**: 3+ years, 4+ years, ≥3 YOE

---

## 9. Making Changes Safely

```bash
# Step 1: Run tests before touching anything
./venv/bin/python -m unittest discover tests

# Step 2: Make your change

# Step 3: Run tests again — must be 100% green
./venv/bin/python -m unittest discover tests

# Step 4: Health check
./venv/bin/python -m cli.check
```

### Safe to Modify
- `pipeline/form_filler.py` — field patterns, narrative detection
- `pipeline/browser.py` — ATS flows, platform adapters, timeouts
- `pipeline/discovery.py` — search queries, experience filters
- `pipeline/scorer.py` — scoring weights and filters
- `pipeline/ai_clients.py` — model routing (verify model availability first)
- `job_materials/job_answer_bank.md` — add new Q&A entries
- `.env` — adjust caps, delays, model names

### Do NOT Modify
- `sources/` — read-only synced files
- `SENSITIVE_PATTERNS` in `pipeline/form_filler.py` — security rules
- LinkedIn exclusion logic in `pipeline/browser.py` and `pipeline/normalize.py`
- `job_materials/Yash_Daga_Resume.pdf`

---

## 10. Quick Command Reference

```bash
# System health (must all pass)
./venv/bin/python -m cli.check

# Queue status summary
./venv/bin/python -m cli.status

# Run all tests
./venv/bin/python -m unittest discover tests

# Verify Chrome only (no apply)
./venv/bin/python -m cli.apply --verify-browser-only

# Discover → Normalize → Apply (full pipeline)
./venv/bin/python -m cli.discover --target 100 --min-exp 1 --max-exp 2
./venv/bin/python -m cli.normalize --india-only
./venv/bin/python -m cli.apply --cap 15 --keep-tabs 7

# Add a learned answer
./venv/bin/python -m cli.learn --question "Are you available immediately?" --answer "Yes, 0 days notice period."

# List all learned answers
./venv/bin/python -m cli.learn --list
```

---

## 11. Known Quirks & Applied Fixes

| Issue | Root Cause | Fix Applied |
|-------|-----------|-------------|
| Chrome "Something went wrong" popup | Playwright kills Chrome uncleanly → `exit_type=Crashed` | `_clear_crash_state()` runs before every launch in `chrome_profiles.py` |
| Ashby/tab-based ATS loops 8 times | Submit ERROR then re-clicks "APPLICATION" tab | Stall detection + `max_steps=5` in `_complete_standard_application_flow` |
| Cutshort redirects to `/profile/all-jobs` | Requires login — not detected as login wall | URL checked early, tab kept open for manual login |
| Resume re-uploaded on every loop step | No per-job upload state tracking | Skip upload if already done on same URL |
| `ResourceWarning: unclosed database` in tests | Raw SQLite cursor not closed | Wrap with `with get_db_connection() as conn:` |

---

*This file is part of the agent documentation suite. Also read: `AGENT_MEMORY.md` (operational memory) and `CONTRIBUTING.md` (full architecture guide).*
