"""
DC Corporate Registration — Open Data CSV Downloader
=====================================================
No scraping needed. DC publishes its full corporate registry as a
public CSV download under Creative Commons Attribution license.

Direct CSV URL (confirmed from catalog.data.gov, updated Dec 2025):
  https://opendata.dc.gov/api/download/v1/items/5238c4fd99c843a1bd7679a243747a8c/csv?layers=0

Dataset fields confirmed:
  - BUSINESS_NAME
  - ENTITY_STATUS     (ACTIVE / INACTIVE / etc.)
  - BUSINESS_ADDRESS
  - EFFECTIVE_DATE    → inc_year
  - MODEL_TYPE        → entity_type (LLC, CORP, etc.)
  - FILE_NUMBER
  - LOCALE            → DC/foreign
  - SUFFIX

Usage:
    from scrapers.dc_open_data import scrape_dc
    results = scrape_dc(keywords=["Training", "Academy"])
"""

import io
import logging
import re
import requests
import pandas as pd

logger = logging.getLogger(__name__)

CSV_URL = (
    "https://opendata.dc.gov/api/download/v1/items/"
    "5238c4fd99c843a1bd7679a243747a8c/csv?layers=0"
)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/122.0.0.0 Safari/537.36"
    )
}

EXCLUDE_KEYWORDS = [
    "SCHOOL", "UNIVERSITY", "COLLEGE", "NONPROFIT", "NON-PROFIT",
    "CHURCH", "MINISTRY", "DAYCARE", "CHILD CARE", "CHILDCARE",
    "PRESCHOOL", "TUTORING", "MONTESSORI", "HEAD START",
    "CHARTER", "DISTRICT", "GOVERNMENT",
]

KNOWLEDGE_KEYWORDS = [
    "TRAINING", "ACADEMY", "CERTIFICATION", "LEARNING", "INSTITUTE",
    "WORKFORCE", "PROFESSIONAL", "EDUCATION", "SKILLS", "DEVELOPMENT",
    "COACHING", "SEMINAR", "BOOTCAMP",
]


def _is_excluded(name: str) -> bool:
    upper = name.upper()
    return any(kw in upper for kw in EXCLUDE_KEYWORDS)


def _matches_keyword(name: str, keywords: list[str]) -> bool:
    upper = name.upper()
    return any(kw.upper() in upper for kw in keywords)


def _extract_city(address: str) -> str:
    """Extract city from DC address string like '1234 K ST NW, WASHINGTON, DC 20005'"""
    if not address:
        return "Washington"
    m = re.search(r",\s*([A-Z][A-Z\s]+),\s*DC\b", str(address).upper())
    if m:
        return m.group(1).strip().title()
    return "Washington"   # default — all DC businesses are in DC


def _extract_year(date_str: str) -> str:
    """Extract year from date strings like '2003-04-15' or '04/15/2003'"""
    if not date_str:
        return ""
    m = re.search(r"\b(19|20)\d{2}\b", str(date_str))
    return m.group() if m else ""


def scrape_dc(
    keywords: list[str] = None,
    status_filter: str = "ACTIVE",
) -> list[dict]:
    """
    Download DC corporate registry CSV and filter for knowledge-industry companies.

    Args:
        keywords      : Filter to companies whose name contains any of these terms.
                        If None, uses default knowledge-industry keywords.
        status_filter : Only keep companies with this status (default: ACTIVE).
                        Pass None to keep all statuses.

    Returns:
        List of company dicts matching the knowledge-industry criteria.
    """
    if keywords is None:
        keywords = KNOWLEDGE_KEYWORDS

    logger.info("DC — downloading corporate registry CSV...")
    try:
        resp = requests.get(CSV_URL, headers=HEADERS, timeout=60)
        resp.raise_for_status()
        logger.info("DC — downloaded %.1f MB", len(resp.content) / 1_048_576)
    except Exception as exc:
        logger.error("DC — CSV download failed: %s", exc)
        return []

    # Parse CSV
    try:
        df = pd.read_csv(io.BytesIO(resp.content), dtype=str, low_memory=False)
        logger.info("DC — total records in registry: %d  columns: %s",
                    len(df), list(df.columns))
    except Exception as exc:
        logger.error("DC — CSV parse failed: %s", exc)
        return []

    # Normalise column names to uppercase for consistent access
    df.columns = [c.strip().upper() for c in df.columns]

    # Identify the business name column (may vary slightly)
    name_col = next(
        (c for c in df.columns if "BUSINESS" in c and "NAME" in c),
        next((c for c in df.columns if "NAME" in c), None)
    )
    if not name_col:
        logger.error("DC — could not find business name column. Columns: %s", list(df.columns))
        return []

    status_col  = next((c for c in df.columns if "STATUS" in c), None)
    date_col    = next((c for c in df.columns if "EFFECTIVE" in c or "DATE" in c), None)
    addr_col    = next((c for c in df.columns if "ADDRESS" in c), None)
    type_col    = next((c for c in df.columns if "MODEL" in c or "TYPE" in c), None)
    file_col    = next((c for c in df.columns if "FILE" in c), None)

    logger.info("DC — using columns: name=%s status=%s date=%s addr=%s",
                name_col, status_col, date_col, addr_col)

    records = []
    for _, row in df.iterrows():
        name = str(row.get(name_col, "") or "").strip()
        if not name or name.upper() == "NAN":
            continue

        # Status filter
        if status_filter and status_col:
            status = str(row.get(status_col, "")).upper()
            if status_filter.upper() not in status:
                continue

        # Must match a knowledge keyword
        if not _matches_keyword(name, keywords):
            continue

        # Must not be excluded
        if _is_excluded(name):
            continue

        address  = str(row.get(addr_col,  "") or "") if addr_col  else ""
        date_raw = str(row.get(date_col,  "") or "") if date_col  else ""
        etype    = str(row.get(type_col,  "") or "") if type_col  else ""
        file_num = str(row.get(file_col,  "") or "") if file_col  else ""
        status   = str(row.get(status_col,"") or "") if status_col else ""

        records.append({
            "company_name": name.title(),
            "city":         _extract_city(address),
            "state":        "DC",
            "inc_year":     _extract_year(date_raw),
            "agent":        "",          # not in this dataset
            "entity_type":  etype.title(),
            "status":       status.title(),
            "file_number":  file_num,
            "source":       "DC OpenData – Corporate Registration CSV",
            "website":      "",
        })

    logger.info("DC — %d knowledge-industry companies found (from %d total active)",
                len(records), len(df))
    return records


# ── Per-keyword wrapper for threaded runner compatibility ─────────────────────
def scrape_dc_keyword(
    keyword: str,
    max_records: int = 50,
    delay: float = 0,    # no delay needed — single CSV download
    **kwargs,
) -> list[dict]:
    """
    Single-keyword wrapper so DC plugs into the same threaded runner as FL/NC.
    Note: DC downloads the full CSV once, so calling this multiple times per
    run is inefficient. The runner detects DC and calls scrape_dc() directly
    instead, but this wrapper is kept for API compatibility.
    """
    results = scrape_dc(keywords=[keyword])
    return results[:max_records]
