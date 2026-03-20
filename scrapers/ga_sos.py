"""
Georgia eCorp Business Search Scraper
======================================
Confirmed selectors from live debug (2026-03-17):
  URL         : https://ecorp.sos.ga.gov/BusinessSearch
  Name field  : input#txtBusinessName
  Contains    : input#rdContains        (SearchCriteria = "Contains")
  Biz Name    : input#rdBusinessName    (SearchType = "BusinessName")
  Search btn  : input#btnSearch
  Results     : table#grid_businessList  (6 cols)
    Col 0 : Business Name
    Col 1 : Control Number
    Col 2 : Entity Type
    Col 3 : Address          (city extracted from here)
    Col 4 : Registered Agent
    Col 5 : Status
  Pagination  : a:has-text('Next >') — JS driven via businessGrid.paging(N)
                NOT a URL link — must click the element directly

Back button strategy:
  Each keyword runs in its own browser instance.
  No back button ever needed — one browser = one keyword = close when done.
"""

import asyncio
import re
import logging
from typing import Optional

from playwright.async_api import async_playwright, Page, TimeoutError as PWTimeout

logger = logging.getLogger(__name__)

SEARCH_URL = "https://ecorp.sos.ga.gov/BusinessSearch"

EXCLUDE_KEYWORDS = [
    "SCHOOL", "UNIVERSITY", "COLLEGE", "NONPROFIT", "NON-PROFIT",
    "CHURCH", "MINISTRY", "DAYCARE", "CHILD CARE", "CHILDCARE",
    "PRESCHOOL", "TUTORING", "MONTESSORI", "HEAD START",
    "CHARTER", "DISTRICT", "GOVERNMENT",
]

# Only keep Active statuses — skip Dissolved, Expired, Redeemed
ACTIVE_STATUSES = ["ACTIVE", "COMPLIANCE"]


def _is_excluded(name: str) -> bool:
    return any(kw in name.upper() for kw in EXCLUDE_KEYWORDS)


def _is_active(status: str) -> bool:
    upper = status.upper()
    return any(s in upper for s in ACTIVE_STATUSES)


def _extract_city(address: str) -> str:
    """
    Extract city from GA address format:
    '417 Rhodes House Drive, Suwanee, GA, 30024'
    City is the second comma-separated segment.
    """
    if not address:
        return ""
    parts = [p.strip() for p in address.split(",")]
    # parts: [street, city, state, zip]
    if len(parts) >= 2:
        return parts[1].strip().title()
    return ""


async def _extract_rows(page: Page) -> list[dict]:
    """
    Extract all data rows from table#grid_businessList on current page.
    Confirmed columns: Name, Control#, EntityType, Address, Agent, Status
    """
    records = []
    try:
        await page.wait_for_selector(
            "table#grid_businessList tbody tr",
            timeout=15_000,
        )
    except PWTimeout:
        logger.warning("GA — results table not found")
        return records

    rows = await page.query_selector_all("table#grid_businessList tbody tr")
    for row in rows:
        cells = await row.query_selector_all("td")
        if len(cells) < 6:
            continue

        name    = (await cells[0].inner_text()).strip()
        ctrl_no = (await cells[1].inner_text()).strip()
        etype   = (await cells[2].inner_text()).strip()
        address = (await cells[3].inner_text()).strip()
        agent   = (await cells[4].inner_text()).strip()
        status  = (await cells[5].inner_text()).strip()

        if not name or _is_excluded(name):
            continue

        # Skip non-active records — debug showed many "Admin. Dissolved"
        if not _is_active(status):
            continue

        records.append({
            "company_name": name.title(),
            "city":         _extract_city(address),
            "state":        "GA",
            "inc_year":     "",      # not on results page — enrich later
            "agent":        agent.title(),
            "entity_type":  etype,
            "status":       status,
            "control_no":   ctrl_no,
            "source":       "SoS Registry – GA eCorp",
            "website":      "",
        })

    return records


async def _get_current_page_num(page: Page) -> int:
    """Read the currently highlighted page number from pagination."""
    try:
        active = await page.query_selector(".current, .activePage, span.pageNumber")
        if active:
            text = (await active.inner_text()).strip()
            m = re.search(r"\d+", text)
            if m:
                return int(m.group())
    except Exception:
        pass
    return 1


async def _scrape_keyword_async(
    keyword: str,
    max_records: int,
    delay: float,
    headless: bool,
) -> list[dict]:
    """
    Scrape GA eCorp for a single keyword.
    Opens its own browser — no back button needed.
    """
    all_records: dict[str, dict] = {}

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(
            headless=headless,
            args=["--disable-blink-features=AutomationControlled"],
        )
        context = await browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/122.0.0.0 Safari/537.36"
            ),
            viewport={"width": 1280, "height": 800},
            locale="en-US",
            timezone_id="America/New_York",
        )
        await context.add_init_script(
            "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
        )
        page = await context.new_page()

        try:
            # ── Load search page ──────────────────────────────────────────
            await page.goto(SEARCH_URL, wait_until="domcontentloaded", timeout=30_000)
            await asyncio.sleep(1)

            # ── Select "Contains" match type ──────────────────────────────
            # Confirmed: input#rdContains  value=Contains
            await page.click("input#rdContains")
            await asyncio.sleep(0.3)

            # ── Select "Business Name" search type ────────────────────────
            # Confirmed: input#rdBusinessName  value=BusinessName
            await page.click("input#rdBusinessName")
            await asyncio.sleep(0.3)

            # ── Fill keyword ──────────────────────────────────────────────
            # Confirmed: input#txtBusinessName
            await page.fill("input#txtBusinessName", keyword)
            await asyncio.sleep(0.3)

            # ── Click Search ──────────────────────────────────────────────
            # Confirmed: input#btnSearch
            await page.click("input#btnSearch")
            await page.wait_for_load_state("domcontentloaded", timeout=20_000)
            await asyncio.sleep(2)

            # ── Paginate and collect ──────────────────────────────────────
            page_num = 1
            while len(all_records) < max_records:
                rows = await _extract_rows(page)

                new = 0
                for rec in rows:
                    key = rec["control_no"] or rec["company_name"]
                    if key not in all_records:
                        all_records[key] = rec
                        new += 1

                logger.info("  GA '%s': page %d → %d new active | total: %d",
                            keyword, page_num, new, len(all_records))

                if len(all_records) >= max_records:
                    break

                # ── Next page ─────────────────────────────────────────────
                # Confirmed: <a class="" href="javascript:businessGrid.paging(N)">Next ></a>
                # Must find the clickable "Next >" anchor (not the .next class one)
                next_btn = None
                for selector in [
                    "a[href*='paging']:has-text('Next')",
                    "a.next:has-text('Next')",
                    "a:has-text('Next >')",
                ]:
                    candidate = await page.query_selector(selector)
                    if candidate:
                        # Make sure it's not disabled/greyed out
                        cls = await candidate.get_attribute("class") or ""
                        if "disabled" not in cls.lower():
                            next_btn = candidate
                            break

                if not next_btn:
                    logger.info("  GA '%s': no more pages after page %d", keyword, page_num)
                    break

                await next_btn.click()
                await asyncio.sleep(delay)

                # Confirm page actually changed
                new_page_num = await _get_current_page_num(page)
                if new_page_num == page_num:
                    # Page didn't change — we're at the last page
                    break
                page_num = new_page_num

        except Exception as exc:
            logger.error("GA '%s' — error: %s", keyword, exc)
        finally:
            await browser.close()

    return list(all_records.values())


def scrape_ga_keyword(
    keyword: str,
    max_records: int = 50,
    delay: float = 2.0,
    headless: bool = True,
    **kwargs,
) -> list[dict]:
    """
    Scrape GA eCorp for one keyword. Called by the threaded runner.
    Each call opens its own browser — safe for parallel execution.
    """
    try:
        loop = asyncio.get_event_loop()
        if loop.is_running():
            import concurrent.futures
            with concurrent.futures.ThreadPoolExecutor() as pool:
                return pool.submit(
                    asyncio.run,
                    _scrape_keyword_async(keyword, max_records, delay, headless),
                ).result()
        return loop.run_until_complete(
            _scrape_keyword_async(keyword, max_records, delay, headless)
        )
    except RuntimeError:
        return asyncio.run(
            _scrape_keyword_async(keyword, max_records, delay, headless)
        )
