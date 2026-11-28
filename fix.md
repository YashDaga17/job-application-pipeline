# Job Application Pipeline — Fixes & Architecture Updates

## Overview of Fixes Applied

This document details all fixes implemented to ensure reliable, high-precision form filling, tab preservation for manual review, and single-tab sequential application flow.

---

### 1. Tab Management & Browser Preservation

- **Single-Tab Sequential Flow**:
  - Removed concurrent background pre-loading (`preload_task`) that caused 2 tabs to open simultaneously and close unexpectedly.
  - Each job is now processed strictly sequentially:
    1. Tab opens in Chrome.
    2. Form fields are scanned, filled, and resume uploaded.
    3. If the form cannot be safely auto-submitted or requires user verification, the tab is **kept open** with the floating review HUD.
    4. The pipeline advances to the next job in a separate tab without closing or refreshing previous review tabs.
- **Chrome Context Persistence on Exit/Pause**:
  - Updated `BrowserAutomation.close(self, force: bool = False)`:
    - If review tabs are open (`len(self._kept_pages) > 0`) and `force=False`, Chrome **remains open** on the desktop session.
    - Pressing `ENTER` or interrupting (`Ctrl+C`) will NOT kill the Chrome browser process or destroy your open application tabs.

---

### 2. Form Filling Precision (Profile & Custom Controls)

- **College / University (`Vellore Institute of Technology`)**:
  - Updated `FIELD_PATTERNS["university"]` to match `school`, `college`, `university`, `institute`, `alma mater`, and custom Greenhouse/Ashby IDs (`school--1`, `input[id*="school"]`).
  - Added autocomplete dropdown suggestion selection: after typing `"Vellore Institute of Technology"`, the automation automatically clicks the visible matching suggestion (`li:has-text("Vellore")`, `[role="option"]`, `.select2-results li`) or executes `ArrowDown + Enter` to satisfy ATS validation requirements.
- **Degree / Discipline (`Bachelor's Degree` / `B.Tech in Computer Science`)**:
  - Broadened `FIELD_PATTERNS["degree"]` to match `Degree*`, `degree`, `major`, `discipline`, `field of study`, and `education level`.
  - Configured custom dropdown selection for `Bachelor's Degree`, `B.Tech`, `Bachelor of Technology`, and `Computer Science`.
- **Phone Number & Country Code (`+91` / `9535417493`)**:
  - Added dedicated pattern matching for country code pickers and inputs.
  - Automatically selects `India (+91)` in custom country code dropdowns and fills `9535417493` into the phone number input.
- **Professional Profile / LinkedIn / Portfolio URLs**:
  - Broadened `FIELD_PATTERNS["linkedin"]` to match `Professional Profile URL`, `profile url`, `social profile`, and custom ATS question IDs (e.g. Greenhouse `question_10358376004`).
  - Correctly fills `https://linkedin.com/in/yashdaga17/` and `https://yashdaga17.github.io/Portfolio/`.
- **Fast Client-Side Batch Injector (`_fast_batch_fill_js`)**:
  - Connected `ProfileDetails` properties (`first_name`, `last_name`, `university`, `degree`, `graduation_year`, `current_city`, `current_location`, etc.) so standard fields are filled instantly across both main frames and embedded `<iframe>` elements.

---

### 3. Multi-Frame Resume Uploading

- **Comprehensive Frame Traversal**:
  - `_upload_resume` now traverses all frames (`roots = [page] + page.frames`) to locate hidden or iframe-embedded file inputs (`input[type="file"]`).
  - Dispatches native React/Vue/Angular `change` and `input` events upon setting files.
- **Custom Dropzone & Button Interception**:
  - Added fallback handler for custom upload buttons (`button:has-text("Attach")`, `button:has-text("Upload resume")`, `label[for*="resume"]`) using Playwright's `expect_file_chooser`.

---

### 4. Form Submission Order & Loop Prevention

- **Submit First Before Intermediate Clicks**:
  - If form fields are filled on the page, the automation attempts final submission first (`button#submit_app`, `button:has-text("Submit Application")`, `input[type="submit"]`).
  - Prevents the automation from getting trapped in an 8-step loop repeatedly clicking `"Apply"` when validation errors or manual review are required.
- **Strict Confirmation Detection**:
  - Requires explicit submission confirmation phrases (`"application submitted"`, `"thank you for applying"`, `"application received"`) to prevent false positive submissions.

---

### 5. Role & 1 YOE Targeting in Discovery & Normalization

- **Regex-Based Senior / Lead / Level II Exclusions**:
  - Excludes `\b(senior|sr\.?|principal|lead|architect|staff|manager|head|director|vp)\b`.
  - Excludes `\b(sde|engineer|developer)[-_ ]?(ii|iii|2|3|4|5)\b`.
  - Excludes `\b([3-9]|\d{2,})\+?\s*(?:years?|yoe|yrs?)\b`.
- **Pre-Flight Queue Filtering**:
  - `python -m cli.normalize` and `python -m cli.apply` validate all entries in `ready_to_apply_queue.md` against target roles (Software Developer, Full Stack, Frontend, Backend, React, Next.js, Python, AI Engineer with 1 YOE) before launching.

---

### 6. Speed & UI Clutter Optimizations (Latest)

- **Removed Review HUD Header**:
  - Disabled the floating `#agy-review-hud` header completely so no extra banners or overlays are injected into your browser tabs.
- **Workable & Multi-Tab ATS Automation**:
  - Automatically switches from `OVERVIEW` to `APPLICATION` tab on Workable (`apply.workable.com`) by clicking `[data-ui="overview-apply-btn"]` / `[data-ui="application-tab"]` / `a:has-text("APPLICATION")`.
- **Search Bar AI Bypassing**:
  - Excluded all search bars and directory filter inputs from AI generation to prevent slow 1000-character responses on search inputs (e.g. Cutshort search box).
- **Eliminated 60s Freezing Pauses**:
  - When CAPTCHA / bot challenge or login is detected, the tab is immediately focused (`bring_to_front()`) and marked for manual input without freezing the entire run for 60 seconds.

---

## Verification & Status

- **Automated Tests**: All 67 unit tests passing (`./venv/bin/python -m unittest discover tests`).
- **Browser Launch Mode**: Verified with `python -m cli.apply --verify-browser-only`.
- **Ready Queue**: Normalized and ready with 80 1 YOE matching roles.
