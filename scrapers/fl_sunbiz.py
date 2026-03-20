"""
Florida SunBiz Scraper  (requests + BeautifulSoup)  — FIXED v3
==============================================================
SunBiz uses POST (not GET) for search submissions.
The GET URL just renders the empty search form.
Results come back in the POST response HTML.
"""

import time
import re
import logging
from typing import Optional

import requests
from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)

SEARCH_URL  = "https://search.sunbiz.org/Inquiry/CorporationSearch/ByName"
DETAIL_BASE = "https://search.sunbiz.org"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/122.0.0.0 Safari/537.36"
    ),
    "Accept":          "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.5",
    "Referer":         SEARCH_URL,
    "Content-Type":    "application/x-www-form-urlencoded",
}

EXCLUDE_KEYWORDS = [
    "SCHOOL", "UNIVERSITY", "COLLEGE", "NONPROFIT", "NON-PROFIT",
    "CHURCH", "MINISTRY", "DAYCARE", "CHILD CARE", "CHILDCARE",
    "PRESCHOOL", "PRE-SCHOOL", "TUTORING", "MONTESSORI",
    "HEAD START", "CHARTER", "DISTRICT",
]


def _is_excluded(name: str) -> bool:
    return any(kw in name.upper() for kw in EXCLUDE_KEYWORDS)


def _get_hidden_fields(session: requests.Session) -> dict:
    """
    GET the search page first to collect any hidden form fields
    (e.g. __RequestVerificationToken or __VIEWSTATE).
    """
    resp = session.get(SEARCH_URL, headers=HEADERS, timeout=15)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")
    hidden = {}
    for inp in soup.find_all("input", {"type": "hidden"}):
        name  = inp.get("name")
        value = inp.get("value", "")
        if name:
            hidden[name] = value
    logger.debug("Hidden fields found: %s", list(hidden.keys()))
    return hidden


def _parse_results_page(html: str) -> tuple[list[dict], Optional[str]]:
    """
    Parse POST response HTML for company rows and next-page link.

    SunBiz results table (confirmed 2025 structure):
      <table class="searchResultsTable">
        <thead>…</thead>
        <tbody>
          <tr>
            <td><a href="/Inquiry/CorporationSearch/GetCorporation?…">NAME</a></td>
            <td>DOC_NUMBER</td>
            <td>ACTIVE</td>
            <td>ENTITY_TYPE</td>
          </tr>
        </tbody>
      </table>
      Pagination: <a href="…">Next List</a>
    """
    soup = BeautifulSoup(html, "html.parser")
    records = []

    # Primary selector — confirmed class name
    table = soup.find("table", {"class": re.compile(r"searchResults", re.I)})

    # Fallback: any table with 4+ columns
    if table is None:
        for t in soup.find_all("table"):
            sample_rows = t.find_all("tr")
            if len(sample_rows) > 2 and len(sample_rows[1].find_all("td")) >= 3:
                table = t
                break

    if table is None:
        # Last resort: print a snippet to help diagnose
        logger.warning("No results table found. Page snippet:\n%s", html[1500:3000])
        return [], None

    for row in table.find_all("tr"):
        if row.find("th"):
            continue
        cols = row.find_all("td")
        if len(cols) < 2:
            continue

        name_tag    = cols[0].find("a")
        name        = name_tag.get_text(strip=True) if name_tag else cols[0].get_text(strip=True)
        if not name or _is_excluded(name):
            continue

        href        = (name_tag.get("href") or "") if name_tag else ""
        detail_url  = href if href.startswith("http") else DETAIL_BASE + href

        records.append({
            "company_name": name,
            "state":        "FL",
            "entity_type":  cols[3].get_text(strip=True) if len(cols) > 3 else "",
            "status":       cols[2].get_text(strip=True) if len(cols) > 2 else "",
            "doc_number":   cols[1].get_text(strip=True) if len(cols) > 1 else "",
            "detail_url":   detail_url,
            "city":         "",
            "inc_year":     "",
            "agent":        "",
            "source":       "SoS Registry – FL SunBiz",
        })

    # Next-page link — SunBiz labels it "Next List"
    next_url = None
    for a in soup.find_all("a"):
        if "next" in a.get_text(strip=True).lower() and a.get("href"):
            href = a["href"]
            next_url = href if href.startswith("http") else DETAIL_BASE + href
            break

    return records, next_url


def _fetch_detail(session: requests.Session, url: str, delay: float = 1.0) -> dict:
    """Visit a company detail page to pull city, inc_year, agent."""
    info = {}
    try:
        time.sleep(delay)
        resp = session.get(url, headers=HEADERS, timeout=15)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")

        # City from principal address block
        for div in soup.find_all("div", {"class": re.compile(r"detail", re.I)}):
            text = div.get_text(" ", strip=True)
            if "Principal Address" in text:
                m = re.search(r"([A-Z][A-Z ]+)\s+FL\s+\d{5}", text)
                if m:
                    info["city"] = m.group(1).strip().title()
                    break

        # Incorporation year from "Date Filed" field
        m = re.search(r"(?:Date Filed|Filed)[:\s]+\d{2}/\d{2}/(\d{4})", resp.text)
        if m:
            info["inc_year"] = m.group(1)

        # Registered agent
        agent_span = soup.find(string=re.compile(r"Registered Agent", re.I))
        if agent_span:
            parent = agent_span.find_parent()
            if parent:
                tag = parent.find_next("span", {"class": re.compile(r"large|name", re.I)})
                if tag:
                    info["agent"] = tag.get_text(strip=True)

    except Exception as exc:
        logger.warning("Detail fetch failed for %s: %s", url, exc)
    return info


def scrape_florida(
    keywords: list[str] = None,
    max_per_keyword: int = 200,
    fetch_details: bool = True,
    delay: float = 2.0,
) -> list[dict]:
    """
    Scrape Florida SunBiz using POST requests.

    Args:
        keywords        : Search terms.
        max_per_keyword : Max records per keyword before moving on.
        fetch_details   : Enrich each record with city/year/agent from detail page.
        delay           : Seconds between requests.
    """
    if keywords is None:
        keywords = ["Training", "Academy", "Certification", "Learning", "Institute"]

    session = requests.Session()
    session.headers.update(HEADERS)
    all_records: dict[str, dict] = {}

    for keyword in keywords:
        logger.info("FL — searching keyword: '%s'", keyword)

        # Step 1: GET the form page to pick up any hidden/token fields
        try:
            hidden = _get_hidden_fields(session)
        except Exception as exc:
            logger.error("FL — failed to load search form: %s", exc)
            hidden = {}

        # Step 2: POST the search form
        # SunBiz form field name is "SearchTerm" (confirmed from HTML source)
        post_data = {
            **hidden,
            "SearchTerm":    keyword,
            "ListNameOrder": "",
        }

        collected = 0
        page_num  = 1
        post_url  = SEARCH_URL  # first page is always a POST to this URL
        use_post  = True        # subsequent pages use GET (next-page links)

        while collected < max_per_keyword:
            try:
                if use_post:
                    resp = session.post(post_url, data=post_data, headers=HEADERS, timeout=20)
                else:
                    resp = session.get(post_url, headers=HEADERS, timeout=20)
                resp.raise_for_status()
            except requests.RequestException as exc:
                logger.error("FL request failed (keyword='%s', page=%d): %s",
                             keyword, page_num, exc)
                break

            records, next_url = _parse_results_page(resp.text)

            if not records and page_num == 1:
                logger.warning(
                    "FL — 0 records on page 1 for keyword '%s'. "
                    "Check HTML structure or rate limiting.",
                    keyword,
                )

            new = 0
            for rec in records:
                key = rec["doc_number"] or rec["company_name"]
                if key not in all_records:
                    all_records[key] = rec
                    collected += 1
                    new += 1

            logger.info("  FL '%s': page %d → %d new rows | total: %d",
                        keyword, page_num, new, len(all_records))

            if not next_url or not records:
                break

            post_url = next_url
            use_post = False   # pagination links are GET requests
            page_num += 1
            time.sleep(delay)

    results = list(all_records.values())

    if fetch_details and results:
        logger.info("FL — enriching %d records from detail pages…", len(results))
        for i, rec in enumerate(results):
            if rec.get("detail_url"):
                detail = _fetch_detail(session, rec["detail_url"], delay=delay * 0.5)
                rec.update({k: v for k, v in detail.items() if v})
            if (i + 1) % 20 == 0:
                logger.info("  FL detail progress: %d / %d", i + 1, len(results))

    logger.info("FL scrape complete — %d companies.", len(results))
    return results


# ─── Per-keyword entry point for multi-threaded runner ────────────────────────
def scrape_florida_keyword(
    keyword: str,
    max_records: int = 50,
    delay: float = 2.0,
) -> list[dict]:
    """
    Scrape a single keyword from FL SunBiz.
    Called by the threaded runner in run_all.py — one thread per keyword.
    """
    session = __import__("requests").Session()
    session.headers.update(HEADERS)
    all_records: dict[str, dict] = {}

    try:
        hidden = _get_hidden_fields(session)
    except Exception as exc:
        logger.error("FL '%s' — failed to load form: %s", keyword, exc)
        return []

    post_data = {**hidden, "SearchTerm": keyword, "ListNameOrder": ""}
    url       = SEARCH_URL
    use_post  = True
    page_num  = 1

    while len(all_records) < max_records:
        try:
            resp = (
                session.post(url, data=post_data, headers=HEADERS, timeout=20)
                if use_post else
                session.get(url, headers=HEADERS, timeout=20)
            )
            resp.raise_for_status()
        except Exception as exc:
            logger.error("FL '%s' page %d failed: %s", keyword, page_num, exc)
            break

        records, next_url = _parse_results_page(resp.text)
        new = 0
        for rec in records:
            key = rec["doc_number"] or rec["company_name"]
            if key not in all_records:
                all_records[key] = rec
                new += 1

        logger.debug("FL '%s' page %d → %d new", keyword, page_num, new)

        if not next_url or not records:
            break

        url      = next_url
        use_post = False
        page_num += 1
        __import__("time").sleep(delay)

    return list(all_records.values())
