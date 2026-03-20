"""
Texas Comptroller Taxable Entity Scraper  —  Playwright version
================================================================
Portal  : https://mycpa.cpa.state.tx.us/coa/Index.html
Method  : Playwright (results load via JavaScript after form submit)
Detail  : Each company detail page is also JS-rendered at coaSearchBtn#

Confirmed page structure from live research:
  Search results list — company names as clickable links
  Detail page fields:
    - Texas Taxpayer Number
    - Mailing Address  (city extracted from here)
    - Right to Transact Business  (ACTIVE / INACTIVE)
    - State of Formation
    - Effective SOS Registration Date  ← inc_year
    - Texas SOS File Number
    - Registered Agent Name            ← agent

Usage:
    from scrapers.tx_comptroller import scrape_texas_keyword
    records = scrape_texas_keyword("Training", max_records=50)
"""

import asyncio
import re
import time
import logging
from typing import Optional

from playwright.async_api import async_playwright, Page, TimeoutError as PWTimeout

logger = logging.getLogger(__name__)

BASE_URL   = "https://mycpa.cpa.state.tx.us/coa/Index.html"
SEARCH_URL = "https://mycpa.cpa.state.tx.us/coa/coaSearchBtn"

EXCLUDE_KEYWORDS = [
    "SCHOOL", "UNIVERSITY", "COLLEGE", "NONPROFIT", "NON-PROFIT",
    "CHURCH", "MINISTRY", "DAYCARE", "CHILD CARE", "CHILDCARE",
    "PRESCHOOL", "TUTORING", "MONTESSORI", "HEAD START",
    "CHARTER", "DISTRICT", "GOVERNMENT",
]


def _is_excluded(name: str) -> bool:
    return any(kw in name.upper() for kw in EXCLUDE_KEYWORDS)


def _extract_year(text: str) -> str:
    """Pull 4-digit year from a date string like '12/04/2003' or '2003-12-04'."""
    m = re.search(r"\b(19|20)\d{2}\b", text)
    return m.group() if m else ""


def _extract_city(address: str) -> str:
    """
    Extract city from TX mailing address.
    Format: '1800 S WASHINGTON ST STE 400\\nAMARILLO, TX 79102-2668'
    City is before the comma on the last line.
    """
    lines = [l.strip() for l in address.splitlines() if l.strip()]
    for line in reversed(lines):
        m = re.match(r"^([A-Z][A-Z\s]+),\s*TX\b", line)
        if m:
            return m.group(1).strip().title()
    return ""


async def _parse_results_page(page: Page) -> list[dict]:
    """
    Extract company names from the search results list.
    TX renders results as a list of anchor tags inside a results div.
    Each link text = company name; clicking it loads the detail page.
    """
    records = []
    try:
        # Wait for results container — TX uses a div with id="coadiv" or similar
        await page.wait_for_selector(
            "table, #coadiv, .results, a[href*='coaSearchBtn']",
            timeout=15_000,
        )
    except PWTimeout:
        logger.warning("TX — results container not found")
        return records

    # Get all result links — each link is a company name
    links = await page.query_selector_all("a[href*='coaSearchBtn'], table tbody tr td a")
    for link in links:
        name = (await link.inner_text()).strip()
        if not name or _is_excluded(name):
            continue
        href = await link.get_attribute("href") or ""
        records.append({
            "company_name": name.title(),
            "state":        "TX",
            "city":         "",
            "inc_year":     "",
            "agent":        "",
            "entity_type":  "",
            "status":       "Active",
            "source":       "TX Comptroller Web",
            "website":      "",
            "_detail_href": href,
        })

    return records


async def _fetch_detail(page: Page, company_name: str) -> dict:
    """
    Click a company link and extract detail fields.
    Detail page confirmed fields:
      Effective SOS Registration Date → inc_year
      Registered Agent Name           → agent
      Mailing Address                 → city
      Right to Transact Business      → status
    """
    info = {}
    try:
        await page.wait_for_selector("body", timeout=10_000)
        content = await page.content()

        # inc_year from "Effective SOS Registration Date"
        m = re.search(r"Effective SOS Registration Date\s+([\d/]+)", content)
        if m:
            info["inc_year"] = _extract_year(m.group(1))

        # agent
        m = re.search(r"Registered Agent Name\s+([A-Z][A-Z\s&,\.]+?)(?:\n|<)", content)
        if m:
            info["agent"] = m.group(1).strip().title()

        # city from mailing address
        m = re.search(r"Mailing Address\s+(.*?)\s+Right to Transact", content, re.DOTALL)
        if m:
            info["city"] = _extract_city(m.group(1))

        # status
        m = re.search(r"Right to Transact Business in Texas\s+(ACTIVE|INACTIVE)", content)
        if m:
            info["status"] = m.group(1).title()

    except Exception as exc:
        logger.warning("TX detail parse failed for '%s': %s", company_name, exc)

    return info


async def _scrape_keyword_async(
    keyword: str,
    max_records: int,
    delay: float,
    fetch_details: bool,
    headless: bool,
) -> list[dict]:
    """Core async Playwright scraper for a single TX keyword."""
    all_records: dict[str, dict] = {}

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        context = await browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/122.0.0.0 Safari/537.36"
            )
        )
        page = await context.new_page()

        # ── Navigate and search ───────────────────────────────────────────
        try:
            await page.goto(BASE_URL, wait_until="networkidle", timeout=30_000)
        except Exception as exc:
            logger.error("TX — failed to load search page: %s", exc)
            await browser.close()
            return []

        # Fill name field and submit
        try:
            await page.fill("input[name='name'], input#name", keyword)
            await page.click("input[type='submit'], button[type='submit']")
            await page.wait_for_load_state("networkidle", timeout=20_000)
        except Exception as exc:
            logger.error("TX — search submit failed for '%s': %s", keyword, exc)
            await browser.close()
            return []

        # ── Paginate through results ──────────────────────────────────────
        page_num = 1
        while len(all_records) < max_records:
            records = await _parse_results_page(page)

            if not records and page_num == 1:
                logger.warning("TX — 0 results on page 1 for keyword '%s'", keyword)
                break

            # Optionally fetch details for each company
            for rec in records:
                key = rec["company_name"]
                if key in all_records:
                    continue

                if fetch_details and rec.get("_detail_href"):
                    try:
                        # Click the company link to load detail
                        link = await page.query_selector(
                            f"a:has-text('{rec['company_name'].upper()}')"
                        )
                        if link:
                            await link.click()
                            await page.wait_for_load_state("networkidle", timeout=15_000)
                            detail = await _fetch_detail(page, rec["company_name"])
                            rec.update({k: v for k, v in detail.items() if v})
                            await page.go_back()
                            await page.wait_for_load_state("networkidle", timeout=15_000)
                            await asyncio.sleep(delay * 0.5)
                    except Exception as exc:
                        logger.warning("TX detail failed for '%s': %s", key, exc)

                rec.pop("_detail_href", None)
                all_records[key] = rec

            logger.info("  TX '%s': page %d → %d new | total: %d",
                        keyword, page_num, len(records), len(all_records))

            # Next page
            next_btn = await page.query_selector(
                "a:has-text('Next'), a:has-text('>'), input[value='Next']"
            )
            if not next_btn:
                break

            try:
                await next_btn.click()
                await page.wait_for_load_state("networkidle", timeout=20_000)
            except PWTimeout:
                logger.warning("TX — next page timeout on page %d", page_num)
                break

            page_num += 1
            await asyncio.sleep(delay)

        await browser.close()

    return list(all_records.values())


def scrape_texas_keyword(
    keyword: str,
    max_records: int = 50,
    delay: float = 2.0,
    fetch_details: bool = False,
    headless: bool = True,
    api_key: Optional[str] = None,   # kept for signature compatibility, ignored
) -> list[dict]:
    """
    Scrape Texas Comptroller for a single keyword using Playwright.

    Args:
        keyword       : Search term e.g. "Training"
        max_records   : Max companies to return for this keyword
        delay         : Seconds between page requests
        fetch_details : If True, visit each company page for city/year/agent
                        (slower but richer data — enable after main scrape is verified)
        headless      : False = show browser window for debugging
    """
    try:
        loop = asyncio.get_event_loop()
        if loop.is_running():
            import concurrent.futures
            with concurrent.futures.ThreadPoolExecutor() as pool:
                return pool.submit(
                    asyncio.run,
                    _scrape_keyword_async(keyword, max_records, delay, fetch_details, headless),
                ).result()
        return loop.run_until_complete(
            _scrape_keyword_async(keyword, max_records, delay, fetch_details, headless)
        )
    except RuntimeError:
        return asyncio.run(
            _scrape_keyword_async(keyword, max_records, delay, fetch_details, headless)
        )
