# Multi-Agent Coordination

## Default Rule

Do not use multiple browser application agents for daily low-credit runs. Multi-agent browser work is reserved for explicit high-credit runs after dedupe and scoring.

## Safe Parallel Pattern

Use one coordinator and multiple application agents.

Coordinator responsibilities:

- Own `application_tracker.md`.
- Own `deduped_jobs.csv`.
- Create batch files.
- Assign non-overlapping batches.
- Merge result files.

Application agent responsibilities:

- Receive exactly one batch file.
- Read profile materials.
- Apply only to jobs in that batch.
- Write a batch result file.
- Do not edit `application_tracker.md` directly.

## Batch Size

- Default: 5 jobs per agent.
- Maximum: 10 jobs per agent when forms are simple.
- For portals requiring login, use smaller batches of 2-3.

## Result File Naming

Use:

`job_pipeline/results/batch_001_result.md`

Each result file should include:

- Submitted jobs with success URL or confirmation evidence.
- Blocked jobs with reason.
- Needs-user-input jobs with exact missing question.
- Skipped jobs with reason.
- Any source pages that were stale/404.

## Avoiding Duplicate Applications

Before an agent applies:

1. Check whether the URL or company/title already appears in `application_tracker.md`.
2. Check whether another active batch contains the same canonical URL.
3. If duplicate, mark skipped and do not apply.

## Scaling Pattern

For a high-credit run from 100 raw jobs:

1. Normalize and dedupe to roughly 50-70 viable jobs.
2. Create 10 batches of 5 jobs or 7 batches of 10 jobs.
3. Run 3-5 application agents at a time, not all batches at once.
4. Merge results before launching the next wave.
5. Re-run dedupe after every wave.

This prevents duplicate submissions and lets the user fix missing answers between waves.

For low-credit daily runs, use one browser application worker and cap submissions according to `job_pipeline/low_credit_daily_config.md`.
