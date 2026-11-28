# Tooling

Use the best available tool for each phase.

## Tavily

When the Tavily AI plugin is available:

- Use search for broad discovery queries.
- Use extract to verify exact job pages before adding them to `raw_jobs.csv`.
- Use map or crawl for company career pages with many public postings.

Keep Tavily output as raw discovery evidence. Do not treat snippets as confirmed openings until the linked page still exists and the role/location match the target.

## Browser Automation

Use the browser only for normal visible application flows. Stop and record a blocked reason for CAPTCHA, login problems, anti-automation warnings, payment walls, or unclear consent/legal questions.

For daily low-credit runs, do not use the browser for discovery. Use the browser only after jobs are deduped, scored, and placed in `job_pipeline/ready_to_apply_queue.md`.

## Apify, Firecrawl, Hunter.io

- Apify/Firecrawl can help collect public job cards from large listing pages.
- Hunter.io can help find recruiter contacts after an application is submitted or blocked.
- Do not use contact-enrichment tools to invent missing application answers.
