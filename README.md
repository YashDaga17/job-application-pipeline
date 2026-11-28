# 🚀 Job Application Pipeline

A **privacy-first, AI-powered job discovery, matching, and automated application platform**. Upload your resume PDF, discover fresh roles tailored to your experience, score fit locally using your own API keys, and let the browser agent apply in the background — while keeping any blocked or incomplete applications open in dedicated Chrome tabs for quick manual completion.

---

## ✨ Key Features

- **📄 Resume-First Onboarding**: Upload or import any PDF resume (`cli.profile import` or `POST /api/resume/upload`). Extracts your name, contact details, education, experience, and skills into an isolated per-user profile (`UserStore`).
- **🎯 Semantic Resume-to-JD Matching**: Scores job descriptions against your resume (`POST /api/match`), explaining matching skills, missing skills, and an `apply` / `stretch` / `skip` recommendation.
- **🔍 Experience-Constrained Discovery**: Searches ATS boards (Lever, Greenhouse, Ashby, Workable, Workday, Wellfound, Naukri, Cutshort) via Tavily while filtering out senior/irrelevant roles.
- **⚡ High-Speed Browser Automation**: Playwright + dedicated Chrome profile (`~/.job_pipeline_chrome_data`), single-pass JS DOM batch filling, asset/tracker blocking, and stall detection.
- **🗂️ Batch Lifecycle & Kept-Open Tabs**: Tracks every application batch in SQLite (`BatchManager`). If an application hits a CAPTCHA, login wall, or custom question, the tab stays open in Chrome so you can finish it manually and mark it complete.
- **🧠 Self-Learning Answer Memory**: Permanently memorizes answers to custom screening questions via CLI (`cli.learn`) or the Web Dashboard.
- **🖥️ Real-Time Web Dashboard**: FastAPI + Dark Mode UI on `http://127.0.0.1:5173` with Excel/CSV upload, drag-and-drop queue prioritization, and `.xlsx` export.
- **🔔 Desktop & Webhook Notifications**: Native OS notifications (macOS, Linux, Windows) and optional Slack/Discord webhooks when a batch finishes.
- **🛡️ Strict Privacy & Security Guardrails**:
  - Runs 100% locally with **your own API keys** — resumes, profiles, and history never leave your machine except masked prompts to your configured LLM.
  - Refuses to auto-fill financial or national ID fields (`__SENSITIVE__` sentinel).
  - Masks PII (`email`, `phone`) before AI calls.
  - Completely excludes LinkedIn to protect your account.

---

## 📦 Prerequisites

- **OS**: macOS, Linux, or Windows
- **Python**: `3.11+`
- **Browser**: Google Chrome installed locally
- **API Keys**:
  - `GEMINI_API_KEY` — Fit scoring, resume parsing, and answer generation (`gemini-3.5-flash-lite`)
  - `TAVILY_API_KEY` — Automated job discovery (optional if importing CSV/Excel job lists)
  - `OPENAI_API_KEY` — Optional, for `gpt-4o` long-form narrative drafting

---

## 🛠️ Step-by-Step Setup

### 1. Clone & Create Virtual Environment

```bash
git clone <your-repo-url>
cd job-application-pipeline-task1

python3 -m venv venv
./venv/bin/python -m pip install --upgrade pip
./venv/bin/pip install -e .
```

*(Optional)* Install `pdfplumber` for enhanced local PDF text extraction (the built-in pure-Python + Gemini PDF parser also works out of the box):

```bash
./venv/bin/pip install -e ".[pdf]"
```

### 2. Install Playwright Browser Dependencies

```bash
./venv/bin/playwright install chromium
```

### 3. Configure `.env`

```bash
cp .env.example .env
```

Edit `.env` and add your API keys:

```ini
GEMINI_API_KEY=your_gemini_api_key_here
TAVILY_API_KEY=your_tavily_api_key_here
OPENAI_API_KEY=your_openai_api_key_here   # optional

# Automation limits
DAILY_SUBMIT_CAP=15
KEEP_TABS_LIMIT=7
APPLY_DELAY_SECONDS=10
HEADLESS=false
```

### 4. Verify System Health

Run the 22-point diagnostic suite before your first run:

```bash
./venv/bin/python -m cli.check
```

---

## 📋 Step-by-Step Usage Guide (Resume → Apply)

### Step 1: Import Your Resume PDF

Parse your resume into your local user profile (`job_pipeline/users/default/profile.json`):

```bash
./venv/bin/python -m cli.profile import /path/to/your_resume.pdf

# Inspect the parsed profile
./venv/bin/python -m cli.profile show
```

### Step 2: Verify Chrome Profile

Ensure Playwright can launch your dedicated automation Chrome profile:

```bash
./venv/bin/python -m cli.apply --verify-browser-only
```

### Step 3: Discover Fresh Jobs

Search for roles matching your experience range (e.g., 1–2 years):

```bash
./venv/bin/python -m cli.discover --target 100 --min-exp 1 --max-exp 2
```

### Step 4: Normalize, Deduplicate & Score

Clean URLs, filter out already-applied or senior roles, and rank the ready queue:

```bash
./venv/bin/python -m cli.normalize --india-only
```

### Step 5: Run Automated Applications

Apply to the top queued jobs in the background. Any jobs needing manual input (CAPTCHA, login, or unknown questions) remain open in Chrome tabs:

```bash
# Headed mode (keeps failed tabs open for manual review)
./venv/bin/python -m cli.apply --cap 15 --keep-tabs 7

# Headless mode (silent background run)
./venv/bin/python -m cli.apply --cap 15 --headless
```

Or run **Discover → Normalize → Apply** in a single command:

```bash
./venv/bin/python -m cli.run_daily --apply
```

---

## 🖥️ Web Dashboard Guide (`http://127.0.0.1:5173`)

Start the dashboard server:

```bash
./venv/bin/python dashboard/app.py
```

Open `http://127.0.0.1:5173` in your browser.

### Dashboard Screens

| Screen | What You Can Do |
|---|---|
| **Dashboard** | View live Submitted, Blocked/Skipped, Ready Queue, and Deduped counts; trigger experience-constrained job discovery; export all data to `.xlsx`. |
| **Applications** | Browse all submitted and blocked applications with status filters and direct links. |
| **Job Listings** | Search/filter discovered and queued jobs, set priority (`high`/`medium`/`low`), drag-and-drop to reorder the apply queue, or remove unwanted roles. |
| **Upload & Import** | Drag-and-drop `.csv`, `.xlsx`, or `.xls` job lists (automatically extracts clickable hyperlinks). |
| **Answer Memory** | View, search, add, and delete memorized answers to custom screening questions. |
| **Configuration** | Inspect active AI models, Chrome profile status, and pipeline limits. |

### REST API Endpoints (Profile, Resume & Batches)

| Method | Endpoint | Purpose |
|---|---|---|
| `GET` / `POST` | `/api/profile` | Read or update the active `UserProfile` |
| `POST` | `/api/resume/upload` | Upload a PDF resume, parse via Gemini, and save to `UserStore` |
| `POST` | `/api/match` | Score a job description against your resume & explain skill match |
| `GET` | `/api/batches` | List application batches and open-tab counts |
| `GET` | `/api/batches/{batch_id}` | Inspect individual jobs and kept-open tabs in a batch |
| `POST` | `/api/batches/{batch_id}/manual-complete` | Mark a kept-open tab as manually submitted |

---

## 🕹️ CLI Quick Reference

| Command | Description |
|---|---|
| `./venv/bin/python -m cli.check` | Run 22 system & security diagnostics |
| `./venv/bin/python -m cli.status` | Show tracker, queue, and materials summary |
| `./venv/bin/python -m cli.profile import <pdf>` | Parse a PDF resume into a `UserProfile` |
| `./venv/bin/python -m cli.profile show` | Display the saved user profile |
| `./venv/bin/python -m cli.discover --target 100 --min-exp 1 --max-exp 2` | Discover fresh jobs |
| `./venv/bin/python -m cli.normalize --india-only` | Deduplicate, score, and build ready queue |
| `./venv/bin/python -m cli.apply --cap 15 --keep-tabs 7` | Apply to queued jobs via Chrome |
| `./venv/bin/python -m cli.learn --question "..." --answer "..."` | Save a reusable screening answer |
| `./venv/bin/python -m cli.learn --list` | List all memorized answers |
| `./venv/bin/python -m cli.run_daily --apply` | Run full daily pipeline end-to-end |

---

## 🧪 Testing

Run the full unit and integration test suite (77 tests):

```bash
./venv/bin/python -m unittest discover tests
```

---

## 📄 License

MIT License. See [CONTRIBUTING.md](CONTRIBUTING.md) for architecture details and how to add new ATS platform adapters.
