# Job Schema

Use this schema for raw and deduped job CSV files.

Required columns:

- `source`: where the job was found, such as Tavily, Wellfound, Cutshort, Naukri, Instahyre, Lever, Greenhouse, Ashby, company site.
- `company`
- `title`
- `location`
- `url`
- `platform`: ATS or portal, such as Lever, Greenhouse, Ashby, Workable, Wellfound, Cutshort, Naukri, Instahyre, Glassdoor, Indeed, company site.
- `role_family`: frontend, full-stack, ai-engineer, product-intern, founding-engineer, backend, test-automation, other.
- `seniority`: intern, entry, junior, mid, senior, staff, unknown.
- `remote_type`: remote, hybrid, onsite, unknown.
- `fit_score`: 0-100.
- `status`: raw, queued, submitted, blocked, skipped, duplicate, needs-user-input.
- `notes`

Dedupe keys:

- Primary: canonical URL with tracking query removed and trailing `/apply` removed.
- Secondary: normalized `company + title + location`.

Canonical URL rules:

- Lowercase host.
- Strip `www.`.
- Remove query parameters such as `lever-origin`, `lever-source`, `gh_src`, `utm_*`, `source`, and similar tracking fields.
- Remove trailing slash.
- For Lever URLs ending in `/apply`, remove `/apply` so the job page and application page match.

Status meanings:

- `queued`: ready for an application agent.
- `submitted`: confirmed thank-you/success page or equivalent.
- `blocked`: site/form prevented normal submission.
- `skipped`: intentionally not applied due to mismatch, duplicate, prior rejection, missing authorization, or user rule.
- `needs-user-input`: potentially good job but missing a truthful answer.
