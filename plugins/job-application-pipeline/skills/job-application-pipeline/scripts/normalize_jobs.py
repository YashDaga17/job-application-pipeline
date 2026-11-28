#!/usr/bin/env python3
"""Normalize, dedupe, and batch job application links."""

from __future__ import annotations

import argparse
import csv
import json
import re
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse


FIELDS = [
    "source",
    "company",
    "title",
    "location",
    "url",
    "canonical_url",
    "platform",
    "role_family",
    "seniority",
    "remote_type",
    "fit_score",
    "status",
    "notes",
]


TRACKING_KEYS = {
    "lever-origin",
    "lever-source",
    "gh_src",
    "source",
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_term",
    "utm_content",
}


def clean_text(value: object) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip())


def canonicalize_url(url: str) -> str:
    url = clean_text(url)
    if not url:
        return ""
    parsed = urlparse(url if "://" in url else f"https://{url}")
    netloc = parsed.netloc.lower()
    if netloc.startswith("www."):
        netloc = netloc[4:]
    path = re.sub(r"/+", "/", parsed.path or "/").rstrip("/")
    if path.endswith("/apply"):
        path = path[: -len("/apply")]
    query_pairs = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=False)
        if k not in TRACKING_KEYS and not k.startswith("utm_")
    ]
    query = urlencode(query_pairs)
    return urlunparse(("https", netloc, path, "", query, ""))


def infer_platform(url: str, given: str = "") -> str:
    if given:
        return clean_text(given)
    host = urlparse(url if "://" in url else f"https://{url}").netloc.lower()
    if "lever.co" in host:
        return "Lever"
    if "greenhouse" in host:
        return "Greenhouse"
    if "ashbyhq" in host:
        return "Ashby"
    if "workable" in host:
        return "Workable"
    if "wellfound" in host:
        return "Wellfound"
    if "cutshort" in host:
        return "Cutshort"
    if "naukri" in host:
        return "Naukri"
    if "instahyre" in host:
        return "Instahyre"
    if "glassdoor" in host:
        return "Glassdoor"
    if "indeed" in host:
        return "Indeed"
    if "linkedin" in host:
        return "LinkedIn"
    return "Company site"


def infer_role_family(title: str, given: str = "") -> str:
    if given:
        return clean_text(given).lower()
    t = title.lower()
    if "frontend" in t or "front-end" in t or "front end" in t:
        return "frontend"
    if "full stack" in t or "full-stack" in t or "fullstack" in t:
        return "full-stack"
    if "ai" in t or "ml" in t or "machine learning" in t or "generative" in t:
        return "ai-engineer"
    if "product" in t and ("engineer" in t or "intern" in t):
        return "product"
    if "founding" in t:
        return "founding-engineer"
    if "backend" in t or "back-end" in t or "back end" in t:
        return "backend"
    if "test" in t or "qa" in t or "automation" in t:
        return "test-automation"
    if "software engineer" in t or "sde" in t:
        return "software-engineer"
    return "other"


def infer_seniority(title: str, given: str = "") -> str:
    if given:
        return clean_text(given).lower()
    t = title.lower()
    if "intern" in t:
        return "intern"
    if "sde i" in t or "software engineer i" in t or "junior" in t:
        return "junior"
    if "senior" in t or "sr." in t or "sr " in t:
        return "senior"
    if "staff" in t or "principal" in t or "lead" in t:
        return "staff"
    return "unknown"


def infer_remote_type(text: str, given: str = "") -> str:
    if given:
        return clean_text(given).lower()
    t = text.lower()
    if "remote" in t:
        return "remote"
    if "hybrid" in t:
        return "hybrid"
    if "onsite" in t or "on-site" in t:
        return "onsite"
    return "unknown"


def infer_fit_score(row: dict[str, str]) -> int:
    text = " ".join(
        row.get(k, "")
        for k in ["title", "location", "notes", "role_family", "seniority", "remote_type"]
    ).lower()
    score = 50
    positives = [
        "frontend",
        "front-end",
        "full stack",
        "full-stack",
        "fullstack",
        "ai engineer",
        "generative ai",
        "product engineer",
        "founding",
        "sde i",
        "junior",
        "react",
        "next.js",
        "node",
        "typescript",
        "python",
        "fastapi",
        "gemini",
        "remote",
        "india",
        "bengaluru",
        "bangalore",
        "hyderabad",
        "chennai",
        "delhi",
        "goa",
    ]
    negatives = [
        "10+ years",
        "7+ years",
        "5+ years",
        "principal",
        "staff",
        "manager",
        "director",
        "us work authorization",
        "canada work authorization",
        "sponsorship",
        "salesforce",
        "sap",
        "autosar",
    ]
    score += sum(3 for term in positives if term in text)
    score -= sum(8 for term in negatives if term in text)
    if row.get("platform") in {"Lever", "Greenhouse", "Ashby", "Workable"}:
        score += 5
    return max(0, min(100, score))


def read_rows(path: Path) -> list[dict[str, str]]:
    if path.suffix.lower() == ".json":
        data = json.loads(path.read_text())
        if isinstance(data, dict):
            data = data.get("jobs", data.get("results", []))
        return [dict(item) for item in data]
    with path.open(newline="") as f:
        return list(csv.DictReader(f))


def normalize_row(row: dict[str, str]) -> dict[str, str]:
    out = {field: clean_text(row.get(field, "")) for field in FIELDS}
    out["url"] = clean_text(row.get("url") or row.get("link") or row.get("href"))
    out["canonical_url"] = canonicalize_url(out["url"])
    out["platform"] = infer_platform(out["url"], out["platform"])
    out["role_family"] = infer_role_family(out["title"], out["role_family"])
    out["seniority"] = infer_seniority(out["title"], out["seniority"])
    out["remote_type"] = infer_remote_type(" ".join([out["title"], out["location"], out["notes"]]), out["remote_type"])
    out["status"] = out["status"] or "queued"
    out["fit_score"] = out["fit_score"] or str(infer_fit_score(out))
    return out


def dedupe(rows: list[dict[str, str]]) -> list[dict[str, str]]:
    seen: set[str] = set()
    output: list[dict[str, str]] = []
    for row in rows:
        key = row["canonical_url"] or "|".join(
            clean_text(row.get(k, "")).lower()
            for k in ["company", "title", "location"]
        )
        if key in seen:
            continue
        seen.add(key)
        output.append(row)
    output.sort(key=lambda r: int(r.get("fit_score") or 0), reverse=True)
    return output


def tracker_fingerprints(path: Path | None) -> tuple[set[str], list[str]]:
    if path is None or not path.is_file():
        return set(), []
    text = path.read_text(errors="ignore")
    urls = {
        canonicalize_url(match.rstrip(".,);]"))
        for match in re.findall(r"https?://[^\s<>)\]]+", text)
    }
    lines = [clean_text(line).lower() for line in text.splitlines()]
    return {url for url in urls if url}, lines


def appears_in_tracker(row: dict[str, str], tracker_urls: set[str], tracker_lines: list[str]) -> bool:
    if row["canonical_url"] and row["canonical_url"] in tracker_urls:
        return True
    company = clean_text(row.get("company", "")).lower()
    title = clean_text(row.get("title", "")).lower()
    if not company or not title:
        return False
    return any(company in line and title in line for line in tracker_lines)


def remove_tracked(rows: list[dict[str, str]], tracker: Path | None) -> tuple[list[dict[str, str]], int]:
    tracker_urls, tracker_lines = tracker_fingerprints(tracker)
    if not tracker_urls and not tracker_lines:
        return rows, 0
    kept = [row for row in rows if not appears_in_tracker(row, tracker_urls, tracker_lines)]
    return kept, len(rows) - len(kept)


def md_cell(value: str) -> str:
    return clean_text(value).replace("|", "/")


def write_csv(path: Path, rows: list[dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(rows)


def write_batches(output_dir: Path, rows: list[dict[str, str]], batch_size: int) -> list[dict[str, object]]:
    batches_dir = output_dir / "batches"
    batches_dir.mkdir(parents=True, exist_ok=True)
    manifest = []
    for index in range(0, len(rows), batch_size):
        batch_rows = rows[index : index + batch_size]
        batch_number = index // batch_size + 1
        path = batches_dir / f"batch_{batch_number:03d}.md"
        lines = [
            f"# Batch {batch_number:03d}",
            "",
            "| # | Company | Title | Location | Fit | Platform | URL | Notes |",
            "|---|---|---|---|---:|---|---|---|",
        ]
        for offset, row in enumerate(batch_rows, start=1):
            lines.append(
                "| {n} | {company} | {title} | {location} | {fit} | {platform} | {url} | {notes} |".format(
                    n=offset,
                    company=md_cell(row["company"]),
                    title=md_cell(row["title"]),
                    location=md_cell(row["location"]),
                    fit=row["fit_score"],
                    platform=md_cell(row["platform"]),
                    url=md_cell(row["url"]),
                    notes=md_cell(row["notes"]),
                )
            )
        path.write_text("\n".join(lines) + "\n")
        manifest.append({"batch": batch_number, "path": str(path), "count": len(batch_rows)})
    return manifest


def write_ready_queue(path: Path, rows: list[dict[str, str]], limit: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "# Ready To Apply Queue",
        "",
        "Jobs here have passed normalization, duplicate checks, tracker checks, and scoring. Apply from top to bottom.",
        "",
        "| Rank | Company | Role | Location | Platform | URL | Apply Mode | Score | Status |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for rank, row in enumerate(rows[:limit], start=1):
        mode = "browser-review"
        if row["platform"] in {"Lever", "Greenhouse", "Ashby", "Workable"}:
            mode = "direct-ats"
        elif row["platform"] in {"Naukri", "Indeed", "Wellfound", "Cutshort", "Instahyre", "Glassdoor"}:
            mode = "portal-quick-apply"
        lines.append(
            "| {rank} | {company} | {title} | {location} | {platform} | {url} | {mode} | {fit} | ready |".format(
                rank=rank,
                company=md_cell(row["company"]),
                title=md_cell(row["title"]),
                location=md_cell(row["location"]),
                platform=md_cell(row["platform"]),
                url=md_cell(row["url"]),
                mode=mode,
                fit=row["fit_score"],
            )
        )
    lines.extend(
        [
            "",
            "## Rules",
            "",
            "- Add only jobs that are ready for browser submission or quick manual submission.",
            "- Keep high-confidence, simple-form, direct ATS jobs at the top.",
            "- Move blocked or unclear jobs to `manual_apply_queue.md` or `legal_questions.md`.",
            "- Do not keep duplicates of jobs already in `application_tracker.md`.",
        ]
    )
    path.write_text("\n".join(lines) + "\n")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--tracker", type=Path)
    parser.add_argument("--batch-size", type=int, default=5)
    parser.add_argument("--max-jobs", type=int, default=100)
    parser.add_argument("--ready-limit", type=int, default=80)
    parser.add_argument("--include-linkedin", action="store_true")
    args = parser.parse_args()

    if args.batch_size < 1:
        raise SystemExit("--batch-size must be at least 1")
    if args.ready_limit < 1:
        raise SystemExit("--ready-limit must be at least 1")

    rows = [normalize_row(row) for row in read_rows(args.input)]
    before_exclusions = len(rows)
    if not args.include_linkedin:
        rows = [row for row in rows if row["platform"] != "LinkedIn"]
    removed_excluded = before_exclusions - len(rows)
    rows = dedupe(rows)
    rows, removed_tracked = remove_tracked(rows, args.tracker)
    rows = rows[: args.max_jobs]
    write_csv(args.output_dir / "deduped_jobs.csv", rows)
    write_ready_queue(args.output_dir / "ready_to_apply_queue.md", rows, args.ready_limit)
    manifest = write_batches(args.output_dir, rows, args.batch_size)
    (args.output_dir / "batch_manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(
        "normalized={normalized} removed_excluded={removed_excluded} removed_tracked={removed_tracked} batches={batches}".format(
            normalized=len(rows),
            removed_excluded=removed_excluded,
            removed_tracked=removed_tracked,
            batches=len(manifest),
        )
    )


if __name__ == "__main__":
    main()
