---
name: job-application-pipeline
description: Discover, dedupe, score, queue, and coordinate job applications for Yash Daga. Use when Codex is asked to find 50-300 software jobs from Tavily, Wellfound, Cutshort, Naukri, Instahyre, Glassdoor, Indeed, company career pages, Lever, Greenhouse, Ashby, Workable, or similar sources; create low-credit ready-to-apply queues; split jobs into 5-10 item batches only for high-credit runs; apply using saved profile materials; maintain application trackers; or avoid duplicate/unsafe job submissions.
---

# Job Application Pipeline

## Workspace Contract

Use this Task-1 project as the source of truth:

- Profile materials: `/Users/yashdaga/.codex/.chatgpt-projects/g-p-6a6c9224e9648191920b5176a7ae8e49/job_materials/`
- Tracker: `/Users/yashdaga/.codex/.chatgpt-projects/g-p-6a6c9224e9648191920b5176a7ae8e49/job_materials/application_tracker.md`
- Pipeline work area: `/Users/yashdaga/.codex/.chatgpt-projects/g-p-6a6c9224e9648191920b5176a7ae8e49/job_pipeline/`
- Legal/unknown question queue: `/Users/yashdaga/.codex/.chatgpt-projects/g-p-6a6c9224e9648191920b5176a7ae8e49/job_pipeline/legal_questions.md`
- Manual handoff queue: `/Users/yashdaga/.codex/.chatgpt-projects/g-p-6a6c9224e9648191920b5176a7ae8e49/job_pipeline/manual_apply_queue.md`
- Low-credit config: `/Users/yashdaga/.codex/.chatgpt-projects/g-p-6a6c9224e9648191920b5176a7ae8e49/job_pipeline/low_credit_daily_config.md`
- Ready queue: `/Users/yashdaga/.codex/.chatgpt-projects/g-p-6a6c9224e9648191920b5176a7ae8e49/job_pipeline/ready_to_apply_queue.md`
- Platform setup checklist: `/Users/yashdaga/.codex/.chatgpt-projects/g-p-6a6c9224e9648191920b5176a7ae8e49/job_pipeline/platform_profile_checklist.md`
- Model routing config: `/Users/yashdaga/.codex/.chatgpt-projects/g-p-6a6c9224e9648191920b5176a7ae8e49/job_pipeline/model_routing_config.md`

Before any application run, read `profile_details.md`, `job_answer_bank.md`, `target_preferences.md`, and `application_tracker.md`.
Also read `job_pipeline/legal_questions.md` and reuse answered rules only when they match the exact question type.
For high-volume or daily requests, read `job_pipeline/low_credit_daily_config.md` and `job_pipeline/model_routing_config.md` before using a browser.

## Operating Rules

- Apply only with truthful profile-backed answers.
- Do not bypass CAPTCHAs, paywalls, access controls, bot protections, login barriers, platform limits, or site terms.
- Do not fabricate salary, legal status, authorization, demographic, previous-application, or consent answers.
- For unknown legal/work-authorization/profile questions, add the exact question to `job_pipeline/legal_questions.md`, mark the job `needs-user-input`, and ask the user for the answer.
- Skip Sprinto unless the user explicitly reverses the skip rule.
- Direct contract through Deel/Rippling/third-party payroll is acceptable.
- Use "Decline to self-identify" or leave blank for voluntary demographic fields unless the user explicitly gives a different preference.
- Prefer roles matching frontend, full-stack, AI engineer, product intern, and founding engineer.
- Prefer India roles and remote roles that clearly allow work from India.
- For weekly runs, discover and apply only to jobs posted, indexed, refreshed, or verified within the last 7 days unless the user explicitly asks for older jobs.
- If credits, time, login state, CAPTCHA, widgets, platform restrictions, or missing information prevent completion, write every remaining viable job to `job_pipeline/manual_apply_queue.md` so the user can continue manually.
- For daily 150-300 job goals, default to low-credit discovery and queueing. Browser submissions are capped at 15 jobs unless the user explicitly requests a higher cap for that run.
- Use the user's Chrome profile named "Yash Daga" with the profile picture only through normal visible browser flows. Do not inspect passwords, cookies, or private profile data.
- Do not use LinkedIn for discovery or applications unless the user explicitly asks later.

## Pipeline

1. Discover 150-300 fresh candidate jobs from multiple source families for daily runs, limited to the last 7 days unless the user explicitly asks for older jobs.
2. Normalize each job into the schema in `references/job-schema.md`.
3. Dedupe by canonical URL first, then company + title + location.
4. Remove already-submitted and blocked jobs from `application_tracker.md`.
5. Score for fit using `references/fit-scoring.md`.
6. Write the top ranked jobs to `job_pipeline/ready_to_apply_queue.md`.
7. In low-credit mode, submit only the capped top slice and put the remaining viable jobs into `job_pipeline/manual_apply_queue.md`.
8. For high-credit runs only, split into batches of 5-10 jobs and coordinate agents through result files.
9. A coordinator merges confirmed results into `application_tracker.md`.
10. A coordinator updates `job_pipeline/manual_apply_queue.md` with any viable jobs not completed automatically.

## Source Strategy

Read `references/source-strategy.md` before running discovery. Use Tavily first when available, especially search/extract/map/crawl tools. Use logged-in portals only through browser interaction, and mark blocked when login, CAPTCHA, or anti-automation controls prevent normal use.

## Multi-Agent Strategy

Read `references/multi-agent-coordination.md` before splitting work. Multi-agent browser application is not the default for daily high-volume runs because it is credit-expensive and can trigger platform controls. Never let multiple agents write to `application_tracker.md` at the same time. Each agent should receive one batch file and produce one result file.

## Scripts

Use `scripts/normalize_jobs.py` after collecting raw job links.

Example:

```bash
python3 plugins/job-application-pipeline/skills/job-application-pipeline/scripts/normalize_jobs.py \
  --input job_pipeline/raw_jobs.csv \
  --output-dir job_pipeline \
  --tracker job_materials/application_tracker.md \
  --batch-size 5 \
  --max-jobs 100
```

The script writes:

- `job_pipeline/deduped_jobs.csv`
- `job_pipeline/batches/batch_001.md`, etc.
- `job_pipeline/batch_manifest.json`

## Application Agent Prompt

Use `templates/application_agent_prompt.md` for each batch agent. Fill in the batch file path and result file path before sending.

## Coordinator Prompt

Use `templates/coordinator_prompt.md` to merge batch results, update the tracker, and plan the next discovery/apply cycle.
