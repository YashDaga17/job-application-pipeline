# Live Application Bug Report

Date: 2026-08-05

This report documents real browser-run failures observed while applying from the live queue. It is intentionally based on screenshots, queue changes, and console logs, not synthetic tests alone.

## Executive Summary

The application automation was failing because it treated source job-board pages and intermediate modals as if they were final application pages. It was also not reliably clicking modal buttons, accepting required terms, selecting the correct employer tab after redirects, or stopping cleanly on employer sign-in gates.

The most important confirmed issue was user-visible: the browser was scrolling the background page behind a Glassdoor/Indeed modal instead of interacting with the modal button in front of it.

Several fixes were added during the session, but end-to-end submission reliability is not yet proven. The live browser work was stopped at the user's request.

## Bugs Encountered

| ID | Area | Evidence | Impact | Current status |
|---|---|---|---|---|
| B001 | Dashboard and queue state | User reported queue still showing old count after many jobs processed. Earlier runs removed jobs only after completion. | Interrupted runs left stale or misleading queue state. | Fixed by per-job queue/tracker updates. Needs more UI validation. |
| B002 | Exact profile fields | User observed random values like `yea`/`yes` entering state or first-name style fields. | Identity fields could be filled incorrectly. | Fixed by keeping exact fields deterministic and limiting AI to long-form prompts. |
| B003 | OpenAI usage | User reported OpenAI key was present but not being used. Live logs showed `OpenAI client initialized with model: gpt-4o`. | Long-form answers may have used lower-quality fallback before routing was corrected. | OpenAI route verified in live run logs. |
| B004 | Source portal handoff | Glassdoor modal showed `Start my application`, but automation was scrolling/clicking behind the widget. | Jobs got blocked before reaching the real employer application. | Partially fixed: modal `Start my application` was clicked in live runs. |
| B005 | Terms modal | Indeed modal showed `Accept Terms and continue`; automation initially missed it. | Handoff stopped on a required legal consent screen. | Improved: later live log showed `Clicked source portal handoff action: Accept Terms and continue`. Further redirect validation still needed. |
| B006 | Wrong tab/page selection | Naukri screenshot said the user was redirected, but automation stayed on the Naukri related-jobs page. | Automation marked a job failed without finding the employer destination. | Partially fixed by preferring external employer tabs and ignoring old source tabs. Needs more real Naukri validation. |
| B007 | Employer page Apply button | ArtPark employer page had a visible `Apply` button, but automation did not click it. | Application stopped before opening the actual form. | Partially fixed by treating Apply/Continue/Next as intermediate actions, not final submit. Needs real retry validation. |
| B008 | Final submit too early | Generic submit selectors could fire before the form flow reached review/submit. | Premature failure and unreliable status. | Improved by removing generic `button[type="submit"]` from final submit path. Needs real ATS validation. |
| B009 | Cap mismatch | `--cap 1` displayed `Will process: 1` but attempted a second row after the first blocked row. | User could not trust run size; queue rows could be consumed unexpectedly. | Fixed by passing only `jobs[:submit_cap]` into the runner. |
| B010 | Browser close traceback | Ctrl-C during live run produced Playwright context-close errors. | Interrupted runs looked like crashes and could create noisy records. | Improved with guarded close handling. |
| B011 | Employer login gate | Apple handoff reached Apple Jobs, then redirected to Apple ID sign-in. | Automation cannot proceed without existing employer account login. | Recorded as `needs-login` manual handoff instead of a generic browser error. |
| B012 | Return-contract bug | Handoff helper returned 2 values in some `needs-input` branches while caller expected 3. | Solventum was incorrectly recorded as a code-level browser error. | Fixed and bad Solventum bookkeeping was removed. |

## Real Run Evidence

### Initial live run

Command used:

```bash
venv/bin/python -m cli.apply --cap 5 --screenshot-dir job_pipeline/results/screenshots_real_check_20260805
```

Observed result:

- 6 jobs were processed by the older flow before stopping.
- All 6 were moved to manual/widget-blocked.
- The ready queue dropped from 50 to 44.
- The run proved queue updates were occurring, but also proved the browser behavior was still not good enough.

Important screenshots:

| Screenshot | What it showed |
|---|---|
| `job_pipeline/results/screenshots_real_check_20260805/artpark__i_hub_robotics__submit-failed_1785930528.png` | Employer page had a visible `Apply` button that automation did not click. |
| `job_pipeline/results/screenshots_real_check_20260805/newagesys_solutions_submit-failed_1785930650.png` | Naukri said the user was redirected, but automation remained on a Naukri related-jobs page. |

### Apple validation

Command used:

```bash
venv/bin/python -m cli.apply --cap 1 --screenshot-dir job_pipeline/results/screenshots_real_check_20260805_modal_consent_fix
```

Observed result:

- Glassdoor modal `Start my application` was clicked.
- Glassdoor `Apply on employer site` was clicked.
- The automation selected the external Apple Jobs tab.
- Apple redirected to Apple ID sign-in.
- Apple was moved to manual handoff with reason: `Employer site requires existing Apple ID sign-in before applying`.

This is a real blocker, not something the automation should fake or bypass.

### Solventum validation

Commands used:

```bash
venv/bin/python -m cli.apply --cap 1 --screenshot-dir job_pipeline/results/screenshots_real_check_20260805_cap_login_fix
venv/bin/python -m cli.apply --cap 1 --screenshot-dir job_pipeline/results/screenshots_real_check_20260805_terms_fix
venv/bin/python -m cli.apply --cap 1 --screenshot-dir job_pipeline/results/screenshots_real_check_20260805_frame_terms_fix
```

Observed result:

- `--cap 1` correctly ran as `Applying 1/1` after the cap fix.
- The `Start my application` modal action was clicked.
- The terms modal appeared with `Accept Terms and continue`.
- A later live log showed `Accept Terms and continue` was clicked and opened a new tab.
- The run was interrupted by the user before final redirect/form behavior could be verified.

Important screenshots:

| Screenshot | What it showed |
|---|---|
| `job_pipeline/results/screenshots_real_check_20260805_cap_login_fix/solventum_error_1785931873.png` | Indeed terms modal blocked the flow. |
| `job_pipeline/results/screenshots_real_check_20260805_terms_fix/solventum_portal-handoff_1785932080.png` | The same `Accept Terms and continue` modal was still visible before frame-aware fallback was added. |

## Fixes Applied During This Session

Main browser automation fixes:

- Added modal-aware source portal handoff logic.
- Added `Start my application` and source portal handoff labels.
- Added terms/consent action labels such as `Accept Terms and continue`.
- Made modal clicks search visible dialogs and frames.
- Added click-and-wait behavior after modal/intermediate actions.
- Added external employer tab selection after source portal redirects.
- Scoped current-job tabs so old tabs do not hijack later applications.
- Added employer account sign-in detection for Apple ID and similar identity providers.
- Changed Workday and normal application flows to click intermediate progress actions before final submit.
- Avoided generic final submit too early.
- Guarded browser close on interruption.

Queue and CLI fixes:

- Queue/tracker/manual files are updated after each processed job.
- `--cap` now limits the number of queue rows processed, not just submitted count.
- Bad Solventum records caused by the return-contract bug were removed and Solventum was restored to the ready queue.
- Apple was corrected from generic browser error to `needs-login`.

Form filling fixes:

- Exact fields remain deterministic.
- AI is reserved for long-form prompts.
- Required application privacy/terms consent can be accepted.
- Optional marketing/news/SMS/company-discovery checkboxes stay unchecked.

## Current Queue and Tracker State

At stop time:

- Ready queue: 43 jobs.
- Current rank 1: Solventum, `AI Scientist - Modern AI Applications`.
- Apple is no longer in ready queue because it reached an Apple ID sign-in gate.
- Solventum is in ready queue because the last run was interrupted while validating the portal terms flow.

Manual handoff includes:

- Apple as `needs-login`.
- Earlier jobs from the broken flow as `widget-blocked`, including ArtPark, ikshavku, tecHindustan, Easyrewardz, Prescient Healthcare Group, and NewAgeSys.

## Remaining Risks

The automation is improved but not proven reliable enough for a 5 to 10 job batch yet.

Known remaining work:

- Verify the post-terms redirect after `Accept Terms and continue`; last run was interrupted before completion.
- Add direct retry support for jobs that were blocked by old code.
- Add visible modal and frame diagnostics into run logs.
- Add platform-specific adapters instead of one generic flow trying to handle every portal.
- Validate Workday sign-up/account-creation flows with a single job before running a batch.
- Clean old `Browser error: Page.wait_for_timeout...` manual entries if they were caused by interruption rather than true job blockers.
- Confirm dashboard count refresh after each queue mutation.

## Recommended Next Steps

Do not run `--cap 5` or larger yet.

Recommended sequence:

1. Run Solventum only with `--cap 1`.
2. Confirm it reaches either the employer form, employer login, CAPTCHA, or a clear required question.
3. If successful, run one non-Glassdoor job from Indeed.
4. Then run one Naukri job.
5. Then run one Workday job.
6. Only after those platform-specific checks pass, run a 5-job batch.

Every live run should save screenshots under a dated folder in `job_pipeline/results/` and should not remove jobs from the ready queue for code-level failures.
