# Source Strategy

## Priority Sources

Use a mix of sources so the list is not overfit to one platform:

- ATS pages: Lever, Greenhouse, Ashby, Workable, Recruitee.
- Job portals: Wellfound, Cutshort, Naukri, Instahyre, Indeed, Glassdoor.
- Company career pages for Indian startups, SaaS, AI, fintech, developer tools, and remote-first companies.
- Tavily for current discovery across the web.
- Firecrawl or Apify, if available, for structured crawling when a site exposes many public job cards.
- Hunter.io only for recruiter outreach after applying, not for form submission.

Read `tooling.md` before choosing between search, extract, map, crawl, browser automation, and optional scraper tools.

## Freshness Rule

For weekly recurring runs, only add jobs that are fresh within the last 7 days:

- Posting page shows a posted, updated, indexed, or deadline date within the last 7 days.
- Tavily result is returned with a recent date and the page still verifies as open.
- Company career page currently lists the role and the role was newly found in this weekly run.

If a role has no visible date but is a high-quality direct ATS posting, include it only when the page verifies as open and mark `notes` with `date not visible; verified live this run`.

Do not recycle older jobs from prior weekly runs unless the user explicitly asks to retry them.

## Tavily Query Families

Run multiple focused searches rather than one broad search:

- `site:jobs.lever.co India Remote "SDE I" "FullStack" apply`
- `site:jobs.lever.co India Remote "Frontend Engineer" "Submit your application" "Resume/CV"`
- `site:jobs.lever.co India Remote "AI Engineer" apply "Resume/CV"`
- `site:boards.greenhouse.io India Remote "Frontend Engineer" apply`
- `site:jobs.ashbyhq.com India Remote "Full Stack Engineer" apply`
- `Wellfound India remote AI engineer frontend full stack startup`
- `Cutshort frontend engineer remote India React Next.js`
- `Naukri AI engineer frontend engineer Bangalore Hyderabad Chennai remote`
- `Instahyre full stack developer React Node India remote`

## Portal Rules

- LinkedIn: excluded unless the user explicitly asks later.
- Naukri, Instahyre, Wellfound, Cutshort, Indeed: use normal browser flows only. If login, CAPTCHA, or platform controls block progress, mark the job as blocked or needs-user-input.
- Company ATS pages are preferred for batch automation because they usually have direct application URLs and clearer success pages.

## Low-Credit Discovery Output

For daily high-volume runs, discovery should be much larger than browser submission:

- Raw target: 150-300 jobs.
- Dedupe target: 80-160 jobs.
- Ready queue: top 40-80 jobs.
- Auto-submit cap: 15 by default, or 25 only when portal profiles are complete and forms are simple.

Do not open every job in a browser. Use search results, snippets, structured listings, and ATS pages to eliminate stale, duplicate, irrelevant, and blocked jobs first.

## Discovery Output

For weekly batch runs, aim for 100-150 fresh raw jobs, expecting 20-40% to be removed as duplicates, stale postings, seniority mismatch, or blocked flows.

Recommended source mix for 150 raw jobs:

- 55 ATS links from Lever/Greenhouse/Ashby/Workable.
- 35 company career page links.
- 35 portal links from Wellfound/Cutshort/Naukri/Instahyre/Indeed.
- 25 remote/global links that clearly hire from India.
