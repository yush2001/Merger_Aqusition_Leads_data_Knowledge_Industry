"""
North Carolina SoS Business Registry Scraper  (requests + BeautifulSoup)
=========================================================================
Portal : https://www.sosnc.gov/online_services/search/by_title/_Business_Registration
Method : POST form submission.  NC uses a classic ASP.NET-style form.
Output : List[dict]

Usage:
    from scrapers.nc_sos import scrape_north_carolina
    results = scrape_north_carolina(keywords=["Training", "Academy"])
"""

import time
import re
import logging
from typing import Optional

import requests
from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)

SEARCH_URL = "https://www.sosnc.gov/online_services/search/by_title/_Business_Registration"
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/122.0.0.0 Safari/537.36"
    ),
    "Referer": SEARCH_URL,
    "Origin":  "https://www.sosnc.gov",
}

EXCLUDE_KEYWORDS = [
    "SCHOOL", "UNIVERSITY", "COLLEGE", "NONPROFIT", "NON-PROFIT",
    "CHURCH", "MINISTRY", "DAYCARE", "CHILD CARE", "PRESCHOOL",
    "TUTORING", "MONTESSORI", "HEAD START", "CHARTER", "DISTRICT",
]


def _is_excluded(name: str) -> bool:
    upper = name.upper()
    return any(kw in upper for kw in EXCLUDE_KEYWORDS)


def _get_viewstate(session: requests.Session) -> dict:
    """
    Fetch the search page and extract ASP.NET hidden fields
    (__VIEWSTATE, __EVENTVALIDATION, etc.) needed for POST.
    """
    resp = session.get(SEARCH_URL, headers=HEADERS, timeout=15)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

    hidden = {}
    for inp in soup.find_all("input", {"type": "hidden"}):
        name  = inp.get("name", "")
        value = inp.get("value", "")
        if name:
            hidden[name] = value

    return hidden


def _parse_results(html: str) -> tuple[list[dict], bool]:
    """
    Parse results table.
    Returns (records, has_more_pages).
    NC typically shows 50 results per page with a "Next" button.
    """
    soup = BeautifulSoup(html, "html.parser")
    records = []

    table = soup.find("table", id=re.compile(r"grid|result|search", re.I))
    if table is None:
        tables = soup.find_all("table")
        # NC usually puts results in the last large table
        for t in reversed(tables):
            if len(t.find_all("tr")) > 2:
                table = t
                break

    if table:
        rows = table.find_all("tr")
        for row in rows[1:]:
            cols = row.find_all("td")
            if len(cols) < 2:
                continue
            name = cols[0].get_text(strip=True)
            if not name or _is_excluded(name):
                continue

            status   = cols[1].get_text(strip=True) if len(cols) > 1 else ""
            ent_type = cols[2].get_text(strip=True) if len(cols) > 2 else ""
            sosid    = cols[3].get_text(strip=True) if len(cols) > 3 else ""
            city     = cols[4].get_text(strip=True) if len(cols) > 4 else ""
            state    = cols[5].get_text(strip=True) if len(cols) > 5 else "NC"

            records.append({
                "company_name": name,
                "city":         city,
                "state":        state or "NC",
                "entity_type":  ent_type,
                "status":       status,
                "sosid":        sosid,
                "inc_year":     "",   # available on detail page
                "agent":        "",   # available on detail page
                "source":       "SoS Registry – NC",
            })

    has_more = bool(soup.find("a", string=re.compile(r"next", re.I)))
    return records, has_more


def scrape_north_carolina(
    keywords: list[str] = None,
    max_per_keyword: int = 200,
    delay: float = 2.5,
) -> list[dict]:
    """
    Scrape NC SoS for knowledge-industry companies.

    Args:
        keywords        : Search terms.
        max_per_keyword : Max records to collect per keyword.
        delay           : Polite delay between requests (seconds).

    Returns:
        Deduplicated list of company dicts.
    """
    if keywords is None:
        keywords = ["Training", "Academy", "Certification", "Learning", "Institute"]

    session = requests.Session()
    all_records: dict[str, dict] = {}  # sosid → record

    for keyword in keywords:
        logger.info("NC — searching keyword: %s", keyword)
        collected = 0
        page = 1

        while collected < max_per_keyword:
            # Refresh hidden fields on first page or re-fetch
            try:
                hidden = _get_viewstate(session)
            except Exception as exc:
                logger.error("NC failed to get viewstate: %s", exc)
                break

            # Build POST payload
            payload = {
                **hidden,
                "ctl00$ContentPlaceHolder1$SearchControl1$txtEntityName": keyword,
                "ctl00$ContentPlaceHolder1$SearchControl1$ddlEntityType": "",
                "ctl00$ContentPlaceHolder1$SearchControl1$ddlStatus":     "Active",
                "ctl00$ContentPlaceHolder1$SearchControl1$btnSearch":     "Search",
            }

            # On subsequent pages, trigger paging event
            if page > 1:
                payload["__EVENTTARGET"]   = (
                    "ctl00$ContentPlaceHolder1$SearchControl1$gvSearchResults"
                )
                payload["__EVENTARGUMENT"] = f"Page${page}"
                payload.pop(
                    "ctl00$ContentPlaceHolder1$SearchControl1$btnSearch", None
                )

            try:
                resp = session.post(
                    SEARCH_URL, data=payload, headers=HEADERS, timeout=20
                )
                resp.raise_for_status()
            except requests.RequestException as exc:
                logger.error("NC POST failed (page %d): %s", page, exc)
                break

            records, has_more = _parse_results(resp.text)
            for rec in records:
                key = rec["sosid"] or rec["company_name"]
                if key not in all_records:
                    all_records[key] = rec
                    collected += 1

            logger.info(
                "  NC '%s': page %d → %d records, total %d",
                keyword, page, len(records), collected,
            )

            if not has_more or not records:
                break

            page += 1
            time.sleep(delay)

    logger.info("NC scrape complete — %d companies collected.", len(all_records))
    return list(all_records.values())


# ─── Per-keyword entry point for multi-threaded runner ────────────────────────
def scrape_nc_keyword(
    keyword: str,
    max_records: int = 50,
    delay: float = 2.0,
) -> list[dict]:
    """
    Scrape a single keyword from NC SoS.
    Called by the threaded runner in run_all.py — one thread per keyword.
    """
    session = __import__("requests").Session()
    all_records: dict[str, dict] = {}
    page = 1

    while len(all_records) < max_records:
        try:
            hidden = _get_viewstate(session)
        except Exception as exc:
            logger.error("NC '%s' — viewstate failed: %s", keyword, exc)
            break

        payload = {
            **hidden,
            "ctl00$ContentPlaceHolder1$SearchControl1$txtEntityName": keyword,
            "ctl00$ContentPlaceHolder1$SearchControl1$ddlEntityType": "",
            "ctl00$ContentPlaceHolder1$SearchControl1$ddlStatus":     "Active",
            "ctl00$ContentPlaceHolder1$SearchControl1$btnSearch":     "Search",
        }
        if page > 1:
            payload["__EVENTTARGET"]   = (
                "ctl00$ContentPlaceHolder1$SearchControl1$gvSearchResults"
            )
            payload["__EVENTARGUMENT"] = f"Page${page}"
            payload.pop("ctl00$ContentPlaceHolder1$SearchControl1$btnSearch", None)

        try:
            resp = session.post(SEARCH_URL, data=payload, headers=HEADERS, timeout=20)
            resp.raise_for_status()
        except Exception as exc:
            logger.error("NC '%s' page %d failed: %s", keyword, page, exc)
            break

        records, has_more = _parse_results(resp.text)
        new = 0
        for rec in records:
            key = rec["sosid"] or rec["company_name"]
            if key not in all_records:
                all_records[key] = rec
                new += 1

        logger.debug("NC '%s' page %d → %d new", keyword, page, new)

        if not has_more or not records:
            break

        page += 1
        __import__("time").sleep(delay)

    return list(all_records.values())
