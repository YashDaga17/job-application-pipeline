# 📘 Technical Architecture & Project Overview

This document provides a comprehensive architectural reference for developers and automated agents working on the **Job Application Pipeline**.

---

## 1. System Vision & Architecture

The Job Application Pipeline automates high-volume, precision job search and application submission for software engineering positions. The system balances **speed**, **accuracy**, and **candidate privacy**:

- **Deterministic Accuracy**: Profile values (Name, Email, Phone, Experience, CTC, Notice Period, Education) are filled deterministically with 0% hallucination risk.
- **AI Narrative Synthesis**: LLMs (`gemini-3.5-flash-lite`, `gpt-4o`) are used exclusively for long-form answers ("Why are you a fit?", "Describe a challenge") backed by `job_answer_bank.md`.
- **Durability & Real-Time Sync**: Pipeline state is synchronized across human-readable markdown manifests (`ready_to_apply_queue.md`, `application_tracker.md`) and high-performance SQLite in WAL (Write-Ahead Logging) mode.

```
┌─────────────────┐       ┌─────────────────┐       ┌─────────────────┐       ┌─────────────────┐
│ Discovery Engine│ ----> │ Normalizer &    │ ----> │ Ready Queue     │ ----> │ Browser Engine  │
│ (Tavily / Excel)│       │ Scorer Pipeline │       │ (pipeline.db)   │       │ (Playwright CDP)│
└─────────────────┘       └─────────────────┘       └─────────────────┘       └─────────────────┘
                                                                                       │
                                                                                       ▼
┌─────────────────┐       ┌─────────────────┐       ┌─────────────────┐       ┌─────────────────┐
│ Web Dashboard   │ <---- │ FastAPI Backend │ <---- │ SQLite Database │ <---- │ Application     │
│ (Port 5173 UI)  │       │ (Asyncio Locks) │       │ (WAL Mode)      │       │ Tracker & State │
└─────────────────┘       └─────────────────┘       └─────────────────┘       └─────────────────┘
```

---

## 2. Component Breakdown

### A. Discovery (`pipeline/discovery.py`, `cli/discover.py`)
- **Tavily Search Ingestion**: Executes targeted search queries focused on India and Remote software engineering opportunities.
- **Experience Filtering**: `build_experience_queries(min_exp, max_exp)` dynamically scopes search terms to `1-3 Years Experience` and filters out Staff, Principal, and Director listings.
- **URL Sanitation**: Verifies `http://` / `https://` schemes and drops directory/index pages via `is_valid_individual_job_url()`.
- **LinkedIn Exclusion**: Rejects all LinkedIn URLs to prevent account automation restrictions.

### B. Normalization & Scoring (`pipeline/normalize.py`, `pipeline/scorer.py`, `cli/normalize.py`)
- **Deduplication Engine**: Normalizes URLs to platform-canonical forms (e.g. stripping tracking query parameters) and deduplicates against `application_tracker.md` and SQLite records.
- **Two-Stage Token-Efficient Scorer**:
  - *Stage 1 (Deterministic Fast-Filter)*: Instant keyword scoring (+3 for positive signals like React/TypeScript/FastAPI/Gemini; -8 for negative signals like 10+ YOE/Salesforce/SAP). Jobs scored < 40 are disqualified for **0 tokens**.
  - *Stage 2 (Parallel AI Scoring)*: High-potential jobs are evaluated concurrently with `ThreadPoolExecutor(max_workers=8)` using compact micro-prompts.
- **Queue Generation**: Writes the top-scored jobs into `job_pipeline/ready_to_apply_queue.md`.

### C. High-Speed Browser Automation (`pipeline/browser.py`, `cli/apply.py`)
- **Chrome User Profile Sync**: Reuses active Chrome cookies and authentication states.
- **Resource & Asset Blocker**: Aborts non-essential network requests (`image`, `media`, `font`, `Google Analytics`, `Hotjar`, `Segment`, `Intercom`, etc.), reducing page load times by 75%.
- **Single-Pass JS DOM Batch Filler (`_fast_batch_fill_js`)**: Injects standard candidate profile fields client-side in <10ms and dispatches native React/Angular/Vue events.
- **Background Multi-Tab Pipelining (`preload_job_page`)**: While Job 1 is being reviewed/submitted, Job 2 is asynchronously opened in a background tab, navigated, and pre-filled.
- **Floating In-Browser HUD (`_inject_review_hud`)**: Injects a sleek status bar at the top of kept review tabs with `Cmd+Enter` one-click submission support.

### D. Self-Learning Answer Memory (`pipeline/answer_learner.py`, `cli/learn.py`)
- **Dual Persistence**: When new screening answers are saved via CLI (`python -m cli.learn`) or Dashboard UI, they are recorded to both `job_materials/job_answer_bank.md` and the SQLite `learned_answers` table.
- **Instant Hot-Reload**: In-memory caching ensures `FormFiller` immediately uses newly learned answers without restarting the process.

### E. Web Dashboard (`dashboard/app.py`, `dashboard/static/`)
- **FastAPI Architecture**: Mounted with CORS security, security response headers (`X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`), and `asyncio.Lock` concurrency guards.
- **Excel Export**: Generates `.xlsx` reports via openpyxl streaming (`/api/export`).
- **Interactive UI Views**:
  1. *Dashboard*: Metric cards, experience-constrained discovery, Excel export.
  2. *Applications*: Historical tracker with status badges and block reasons.
  3. *Job Listings*: Drag-and-drop priority ordering and queue removal.
  4. *Upload & Import*: Spreadsheet file dropzone with row and size caps.
  5. *Answer Memory*: Visual CRUD interface for memorized screening questions.
  6. *Configuration*: Real-time environment and API status inspector.

---

## 3. Dedicated Platform Adapters

The browser engine features specialized adapters for major ATS platforms:

| Platform | URL Signature | Special Handling Mechanism |
|---|---|---|
| **Ashby** | `jobs.ashbyhq.com/*` | Single-page form, direct input matching, custom question AI synthesis, native submit trigger. |
| **Lever** | `jobs.lever.co/*` | Resume-first auto-populate, exact regex button matching, `change` event dispatching. |
| **Greenhouse** | `job-boards.greenhouse.io/*` | Standard ID mapping (`#first_name`, `#email`), custom radio group solvers. |
| **Workday** | `*.myworkdayjobs.com/*` | Multi-step wizard navigation, required privacy consent acceptance, optional marketing deselection, account creation with keychain password storage. |
| **Wellfound** | `wellfound.com/jobs/*` | Directory URL exclusion, application drawer opening, tailored pitch note generator. |
| **Naukri** | `naukri.com/job-listings*` | Search listing exclusion, 1-click apply, chatbot drawer questionnaire answering, external redirect tracking. |

---

## 4. Security & Safety Guardrails

```mermaid
flowchart LR
    A[Form Input Label] --> B{Sensitive Pattern Match?}
    B -->|Credit Card / Bank / SSN / Aadhaar / PAN| C[Block Auto-Fill\nReturn __SENSITIVE__]
    B -->|Normal Profile Field| D[Deterministic Auto-Fill]
    B -->|Open-Ended Narrative| E[AI Narrative Draft]
    C --> F[Keep Tab for User Review]
```

1. **Anti-Phishing Data Protection**:
   - `SENSITIVE_PATTERNS` strictly protects financial information (Credit/Debit cards, CVV, Bank accounts, Routing numbers, Crypto wallets) and national IDs (SSN, Aadhaar, PAN Card, Passport numbers).
   - Matched fields return `REVIEW_SENTINEL` (`__SENSITIVE__`) and trigger manual review.
2. **SSRF URL Protection**:
   - Disallows dangerous schemes (`javascript:`, `file://`, `data:`, `about:`, `blob:`, `ftp:`) and blocks internal loopback/metadata endpoints (`127.0.0.1`, `169.254.169.254`, private IP subnets).
3. **LinkedIn Exclusion**:
   - Strictly enforced across discovery, normalizer, ready queue, and browser automation to protect candidate accounts.
4. **PII Masking**:
   - Candidate email and phone numbers are masked before sending prompts to external LLM APIs.
5. **Dashboard Hardening**:
   - Locked CORS origins, 15 MB / 5,000 row upload caps, filename path sanitization, and concurrency locks.

---

## 5. Database Schema (`job_pipeline/pipeline.db`)

SQLite database configured with **WAL mode** (`PRAGMA journal_mode=WAL`) and `PRAGMA busy_timeout=5000`:

### `jobs` Table
```sql
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    company TEXT NOT NULL,
    title TEXT NOT NULL,
    url TEXT UNIQUE NOT NULL,
    location TEXT,
    platform TEXT,
    role_family TEXT,
    seniority TEXT,
    remote_type TEXT,
    fit_score INTEGER DEFAULT 50,
    ai_score INTEGER,
    ai_reason TEXT,
    status TEXT DEFAULT 'raw',
    source TEXT,
    notes TEXT,
    display_order INTEGER,
    priority TEXT DEFAULT 'high',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
```

### `applications` Table
```sql
CREATE TABLE IF NOT EXISTS applications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    company TEXT NOT NULL,
    title TEXT NOT NULL,
    url TEXT UNIQUE NOT NULL,
    status TEXT NOT NULL,
    notes TEXT,
    applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
```

### `learned_answers` Table
```sql
CREATE TABLE IF NOT EXISTS learned_answers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    question TEXT UNIQUE NOT NULL,
    answer TEXT NOT NULL,
    field_key TEXT DEFAULT '',
    source TEXT DEFAULT 'manual',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
```
