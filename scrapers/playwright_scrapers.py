"""
Playwright-Based SoS Scrapers  (GA · VA · TX · MD · DC · SC · TN · KY)
========================================================================
These portals rely on JavaScript rendering, AJAX calls, or ASP.NET
UpdatePanels that don't work with plain requests.  Playwright drives a
real browser so they work reliably.

Requirements:
    pip install playwright
    playwright install chromium

Usage:
    import asyncio
    from scrapers.playwright_scrapers import scrape_state
    results = asyncio.run(scrape_state("GA", keywords=["Training", "Academy"]))
"""

import asyncio
import logging
import re
import time
from typing import Optional

from playwright.async_api import async_playwright, Page, TimeoutError as PWTimeout

logger = logging.getLogger(__name__)

# ─── Exclude list shared across all states ────────────────────────────────────
EXCLUDE_KEYWORDS = [
    "SCHOOL", "UNIVERSITY", "COLLEGE", "NONPROFIT", "NON-PROFIT",
    "CHURCH", "MINISTRY", "DAYCARE", "CHILD CARE", "PRESCHOOL",
    "TUTORING", "MONTESSORI", "HEAD START", "CHARTER", "DISTRICT",
]


def _is_excluded(name: str) -> bool:
    upper = name.upper()
    return any(kw in upper for kw in EXCLUDE_KEYWORDS)


# ─── Per-state portal configuration ───────────────────────────────────────────
STATE_CONFIG = {
    "GA": {
        "url":          "https://ecorp.sos.ga.gov/BusinessSearch",
        "name_input":   "input#txtBusinessName, input[name='txtBusinessName']",
        "search_btn":   "button#btnSearch, button[name='btnSearch']",
        "results_table":"table.k-grid-table, table#searchResultsTable",
        "next_btn":     "a.k-pager-nav[title='Go to the next page'], a:has-text('Next')",
        "col_map":      {"name": 0, "entity_type": 1, "status": 2, "city": 3, "state_col": 4},
        "status_filter":"Active",
    },
    "VA": {
        "url":          "https://cis.scc.virginia.gov/EntitySearch/Index",
        "name_input":   "input#BusinessName, input[name='EntityName']",
        "search_btn":   "button[type='submit'], input[value='Search']",
        "results_table":"table.table, table#searchResults",
        "next_btn":     "a:has-text('Next'), li.next > a",
        "col_map":      {"name": 0, "entity_type": 1, "status": 2, "city": 3},
        "status_filter":"Active",
    },
    "TX": {
        "url":          "https://mycpa.cpa.state.tx.us/coa/",
        "name_input":   "input#entityName, input[name='name']",
        "search_btn":   "input[value='Search'], button:has-text('Search')",
        "results_table":"table#searchResultsTable, table.results",
        "next_btn":     "a:has-text('Next Page'), a:has-text('>')",
        "col_map":      {"name": 0, "city": 1, "state_col": 2, "status": 3},
        "status_filter":"Active",
    },
    "MD": {
        "url":          "https://egov.maryland.gov/BusinessExpress/EntitySearch",
        "name_input":   "input#BusinessName, input[name='BusinessName']",
        "search_btn":   "button#searchBus1, button.btn-info:has-text('Search'), button:has-text('Search')",
        "results_table":"table#newTblBusSearch, table.table-bordered",
        "next_btn":     "a:has-text('Next'), .pagination .next a",
        "col_map":      {"name": 1, "status": 2},
        "status_filter":"Active",
    },
    "DC": {
        "url":          "https://corponline.dcra.dc.gov/BizEntity.aspx",
        "name_input":   "input#NameTB, input[name*='Name']",
        "search_btn":   "input[value='Search'], button:has-text('Search')",
        "results_table":"table.GridView, table#gvSearchResults",
        "next_btn":     "a:has-text('Next'), a[id*='Next']",
        "col_map":      {"name": 0, "entity_type": 1, "status": 2, "city": 3},
        "status_filter":"Active",
    },
    "SC": {
        "url":          "https://businessfilings.sc.gov/BusinessFiling/Entity/Search",
        "name_input":   "input#SearchTextBox, input[name='EntityName']",
        "search_btn":   "button[type='submit']",
        "results_table":"table#EntitySearchResultsTable",
        "next_btn":     "a:has-text('Next'), a[rel='next']",
        "col_map":      {"name": 0, "entity_type": 2, "status": 3, "city": 4},
        "status_filter":"Active",
    },
    "TN": {
        "url":          "https://tnbear.tn.gov/Ecommerce/FilingSearch.aspx",
        "name_input":   "input#ctl00_MainContent_txtBusinessName, input[name*='BusinessName']",
        "search_btn":   "input#ctl00_MainContent_btnSearch, input[value='Search']",
        "results_table":"table#ctl00_MainContent_GridView1, table.GridView",
        "next_btn":     "a:has-text('Next'), a[id*='Next']",
        "col_map":      {"name": 0, "entity_type": 1, "status": 2, "city": 3},
        "status_filter":"Active",
    },
    "KY": {
        "url":          "https://sosbes.sos.ky.gov/BusSearchNProfile/search.aspx",
        "name_input":   "input#MainContent_txtSearch, input[name*='txtSearch']",
        "search_btn":   "input#MainContent_BSearch, input[value='Search']",
        "results_table":"table#MainContent_gvSearchResults, table.Grid",
        "next_btn":     "a:has-text('Next'), a[id*='Next']",
        "col_map":      {"name": 0, "entity_type": 3, "status": 2},
        "status_filter":"Active",
        "checkbox":     "input#MainContent_cbActiveonly",
    },
}


async def _extract_table_rows(page: Page, config: dict) -> list[dict]:
    """
    Extract all visible rows from the results table on the current page.
    Uses col_map to map column indices → field names.
    """
    records = []
    col_map = config["col_map"]
    state_code = ""  # filled below

    # Infer state from URL
    for st, cfg in STATE_CONFIG.items():
        if cfg["url"] in page.url or page.url.startswith(cfg["url"].rsplit("/", 1)[0]):
            state_code = st
            break

    try:
        # Wait for table to appear
        await page.wait_for_selector(
            config["results_table"], timeout=15_000
        )
    except PWTimeout:
        logger.warning("Results table not found on page: %s", page.url)
        return records

    rows = await page.query_selector_all(
        f"{config['results_table']} tbody tr"
    )

    for row in rows:
        cells = await row.query_selector_all("td")
        if not cells:
            continue

        async def cell_text(idx: int) -> str:
            if idx < len(cells):
                return (await cells[idx].inner_text()).strip()
            return ""

        name = await cell_text(col_map.get("name", 0))
        if not name or _is_excluded(name):
            continue

        city     = await cell_text(col_map.get("city", -1))        if "city"      in col_map else ""
        ent_type = await cell_text(col_map.get("entity_type", -1)) if "entity_type" in col_map else ""
        status   = await cell_text(col_map.get("status", -1))       if "status"    in col_map else ""

        records.append({
            "company_name": name,
            "city":         city,
            "state":        state_code,
            "entity_type":  ent_type,
            "status":       status,
            "inc_year":     "",
            "agent":        "",
            "source":       f"SoS Registry – {state_code}",
        })

    return records


async def _scrape_single_keyword(
    page: Page,
    state: str,
    keyword: str,
    max_records: int,
    delay: float,
) -> list[dict]:
    """Run a single keyword search on a state portal and paginate."""
    config = STATE_CONFIG[state]
    records: dict[str, dict] = {}

    # Navigate to search page
    await page.goto(config["url"], wait_until="networkidle", timeout=30_000)
    await asyncio.sleep(1)

    # Check "active only" checkbox if configured
    if "checkbox" in config:
        try:
            cb = await page.query_selector(config["checkbox"])
            if cb and await cb.is_visible() and not await cb.is_checked():
                await cb.check()
                await asyncio.sleep(0.3)
        except Exception:
            pass

    # Fill in search box
    try:
        inp = await page.query_selector(config["name_input"])
        if inp and await inp.is_visible():
            await inp.fill(keyword)
        else:
            await page.fill(config["name_input"], keyword)
    except Exception as exc:
        logger.error("%s — could not fill name input for keyword '%s': %s", state, keyword, exc)
        return []

    # Click search button
    try:
        btn = await page.query_selector(config["search_btn"])
        if btn:
            try:
                await btn.click(timeout=5000)
            except Exception:
                await page.evaluate("arguments[0].click()", btn)
        else:
            await page.keyboard.press("Enter")
        await page.wait_for_load_state("networkidle", timeout=20_000)
        await asyncio.sleep(2)
    except Exception as exc:
        logger.error("%s — search click failed for keyword '%s': %s", state, keyword, exc)
        return []

    page_num = 1
    while len(records) < max_records:
        rows = await _extract_table_rows(page, config)
        for rec in rows:
            key = rec["company_name"] + "|" + rec.get("city", "")
            if key not in records:
                records[key] = rec

        logger.info(
            "  %s '%s': page %d → %d rows, total unique: %d",
            state, keyword, page_num, len(rows), len(records),
        )

        # Try to go to next page
        next_btn = await page.query_selector(config["next_btn"])
        if not next_btn:
            break

        is_disabled = await next_btn.get_attribute("aria-disabled")
        if is_disabled == "true":
            break

        try:
            await next_btn.click()
            await page.wait_for_load_state("networkidle", timeout=20_000)
        except PWTimeout:
            logger.warning("%s — next page click timed out", state)
            break

        page_num += 1
        await asyncio.sleep(delay)

    return list(records.values())


async def scrape_state_async(
    state: str,
    keywords: list[str] = None,
    max_per_keyword: int = 200,
    delay: float = 2.0,
    headless: bool = True,
) -> list[dict]:
    """
    Async entry-point for a single state using Playwright.

    Args:
        state           : Two-letter state code (must be in STATE_CONFIG).
        keywords        : Search terms to iterate over.
        max_per_keyword : Stop pagination after this many records per keyword.
        delay           : Polite pause between page loads.
        headless        : False = show browser window (useful for debugging).

    Returns:
        Deduplicated list of company dicts.
    """
    if state not in STATE_CONFIG:
        raise ValueError(f"State '{state}' not in STATE_CONFIG. Valid: {list(STATE_CONFIG.keys())}")

    # MD and GA require non-headless due to anti-bot detection
    if state in ("MD", "GA"):
        headless = False

    if keywords is None:
        keywords = ["Training", "Academy", "Certification", "Learning", "Institute"]

    all_records: dict[str, dict] = {}

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(
            headless=headless,
            args=["--disable-blink-features=AutomationControlled"]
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
            java_script_enabled=True,
        )
        await context.add_init_script(
            "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
        )
        page = await context.new_page()

        for keyword in keywords:
            logger.info("%s — keyword: %s", state, keyword)
            try:
                recs = await _scrape_single_keyword(
                    page, state, keyword, max_per_keyword, delay
                )
                for rec in recs:
                    key = rec["company_name"] + "|" + rec.get("city", "")
                    all_records[key] = rec
            except Exception as exc:
                logger.error("%s — keyword '%s' failed: %s", state, keyword, exc)

            await asyncio.sleep(delay)

        await browser.close()

    logger.info("%s scrape complete — %d companies.", state, len(all_records))
    return list(all_records.values())


def scrape_state(
    state: str,
    keywords: list[str] = None,
    max_per_keyword: int = 200,
    delay: float = 2.0,
    headless: bool = True,
) -> list[dict]:
    """
    Synchronous wrapper around scrape_state_async.
    Handles existing event loops (e.g. Jupyter notebooks).
    """
    try:
        loop = asyncio.get_event_loop()
        if loop.is_running():
            # Jupyter / IPython — use nest_asyncio or run in thread
            import concurrent.futures
            with concurrent.futures.ThreadPoolExecutor() as pool:
                future = pool.submit(
                    asyncio.run,
                    scrape_state_async(state, keywords, max_per_keyword, delay, headless),
                )
                return future.result()
        else:
            return loop.run_until_complete(
                scrape_state_async(state, keywords, max_per_keyword, delay, headless)
            )
    except RuntimeError:
        return asyncio.run(
            scrape_state_async(state, keywords, max_per_keyword, delay, headless)
        )
