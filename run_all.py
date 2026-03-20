"""
run_all.py — Master Orchestrator  (Multi-Threaded)
===================================================
Two levels of parallelism:

  Level 1 — Keywords in parallel (within each state)
            Each keyword search runs in its own thread.
            e.g. FL searches "Training", "Academy", "Certification" simultaneously.
            KEYWORD_THREADS = 3  (safe for most portals, won't trigger rate-limiting)

  Level 2 — States in parallel
            requests-based states (FL, NC) run concurrently with each other.
            Playwright states run sequentially (each needs its own browser instance;
            running too many simultaneously causes memory issues on a laptop).
            STATE_THREADS = 2  for requests states only.

Usage:
    python run_all.py                        # all 10 states
    python run_all.py --states FL NC GA      # specific states
    python run_all.py --dry-run              # test without HTTP
    python run_all.py --states FL --threads 5  # override keyword thread count
"""

import argparse
import logging
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from threading import Lock

# ── Logging ───────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(name)s — %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("run_all")

# ── Path setup ────────────────────────────────────────────────────────────────
sys.path.insert(0, str(Path(__file__).resolve().parent))

from scrapers.fl_sunbiz           import scrape_florida_keyword   # per-keyword function
from scrapers.nc_sos              import scrape_nc_keyword         # per-keyword function
from scrapers.tx_comptroller      import scrape_texas_keyword       # API + web fallback
from scrapers.dc_open_data        import scrape_dc                   # bulk CSV download
from scrapers.ga_sos              import scrape_ga_keyword             # Playwright per-keyword
from scrapers.playwright_scrapers import scrape_state
from pipeline                     import process_and_save

# ── Config ────────────────────────────────────────────────────────────────────
# Point to the master file — update this path if your Excel is stored elsewhere
import os
OUTPUT_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "Knowledge_Industry_Master_Dataset.xlsx")

KEYWORDS = [
    "Training",
    "Academy",
    "Certification",
    "Learning",
    "Institute",
    "Workforce",
    "Professional Development",
]

REQUESTS_STATES  = {"FL": scrape_florida_keyword, "NC": scrape_nc_keyword}
PLAYWRIGHT_STATES = ["VA", "MD", "SC", "KY"]
TX_STATE          = {"TX": scrape_texas_keyword, "GA": scrape_ga_keyword}  # Playwright per-keyword
CSV_STATES        = {"DC": scrape_dc}               # bulk CSV download — no scraping needed
ALL_STATES        = list(REQUESTS_STATES.keys()) + list(TX_STATE.keys()) + list(CSV_STATES.keys()) + PLAYWRIGHT_STATES

MAX_PER_KEYWORD  = 50    # 50 per keyword × 7 keywords = ~350 per state
DELAY            = 2.0   # seconds between page requests within a thread
FETCH_DETAILS    = False # skip detail pages until final enrichment pass
KEYWORD_THREADS  = 3     # parallel keyword searches per state (keep ≤ 4 to avoid blocks)
STATE_THREADS    = 2     # parallel states for requests-based scrapers only

# Thread-safe lock for writing to shared results list
_results_lock = Lock()


# ─── Mock data for dry-run ────────────────────────────────────────────────────
def _mock_records(state: str, n: int = 5) -> list[dict]:
    return [
        {
            "company_name": f"Mock Training LLC #{i}",
            "city":         "Test City",
            "state":        state,
            "inc_year":     str(2000 - i),
            "agent":        "Test Agent",
            "website":      "",
            "entity_type":  "LLC",
            "status":       "Active",
            "source":       f"SoS Registry – {state}",
        }
        for i in range(1, n + 1)
    ]


# ─── Per-keyword threaded runner (requests-based states) ──────────────────────
def _run_keyword(state: str, keyword: str, scrape_fn, dry_run: bool) -> tuple[str, str, list[dict]]:
    """
    Runs a single keyword search for a requests-based state.
    Returns (state, keyword, records) so the caller can log results clearly.
    """
    if dry_run:
        time.sleep(0.2)   # tiny sleep to simulate work
        return state, keyword, _mock_records(state, 3)
    try:
        records = scrape_fn(
            keyword=keyword,
            max_records=MAX_PER_KEYWORD,
            delay=DELAY,
        )
        return state, keyword, records
    except Exception as exc:
        logger.error("%s '%s' — thread failed: %s", state, keyword, exc)
        return state, keyword, []


def scrape_state_threaded(state: str, scrape_fn, dry_run: bool) -> list[dict]:
    """
    Scrape a requests-based state by running all keywords in parallel threads.
    KEYWORD_THREADS keywords run simultaneously.
    """
    logger.info("▶  %s — launching %d keyword threads (parallel)", state, KEYWORD_THREADS)
    all_records: dict[str, dict] = {}   # dedup by doc_number or name

    with ThreadPoolExecutor(max_workers=KEYWORD_THREADS) as executor:
        futures = {
            executor.submit(_run_keyword, state, kw, scrape_fn, dry_run): kw
            for kw in KEYWORDS
        }
        for future in as_completed(futures):
            st, keyword, records = future.result()
            new = 0
            for rec in records:
                key = rec.get("doc_number") or rec["company_name"]
                if key not in all_records:
                    all_records[key] = rec
                    new += 1
            logger.info("  ✔  %s '%s' → %d new records (total: %d)",
                        st, keyword, new, len(all_records))

    return list(all_records.values())


# ─── Playwright states run sequentially (one browser per state) ───────────────
def scrape_playwright_state(state: str, dry_run: bool) -> list[dict]:
    if dry_run:
        logger.info("%s — DRY RUN mock", state)
        return _mock_records(state, 5)
    logger.info("▶  %s — launching Playwright browser", state)
    return scrape_state(
        state=state,
        keywords=KEYWORDS,
        max_per_keyword=MAX_PER_KEYWORD,
        delay=DELAY,
        headless=True,
    )


# ─── Main ─────────────────────────────────────────────────────────────────────
def main():
    parser = argparse.ArgumentParser(description="SoS Knowledge-Industry Scraper (multi-threaded)")
    parser.add_argument("--states",  nargs="+", default=ALL_STATES)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--output",  default=OUTPUT_FILE)
    parser.add_argument(
        "--threads", type=int, default=KEYWORD_THREADS,
        help=f"Keyword threads per state (default: {KEYWORD_THREADS}, max recommended: 4)",
    )
    args = parser.parse_args()

    states          = [s.upper() for s in args.states]
    dry_run         = args.dry_run
    out_file        = args.output
    keyword_threads = args.threads

    logger.info("=" * 60)
    logger.info("  SoS Scraper — Multi-Threaded")
    logger.info("  States         : %s", ", ".join(states))
    logger.info("  Keyword threads: %d per state", keyword_threads)
    logger.info("  State threads  : %d (requests states only)", STATE_THREADS)
    logger.info("  Max per keyword: %d", MAX_PER_KEYWORD)
    logger.info("  Mode           : %s", "DRY RUN" if dry_run else "LIVE")
    logger.info("=" * 60)

    all_raw: list[dict] = []
    state_counts: dict[str, int] = {}
    start_time = time.time()

    # ── Split states into requests vs playwright ──────────────────────────
    req_states  = [s for s in states if s in REQUESTS_STATES]
    tx_states   = [s for s in states if s in TX_STATE]
    csv_states  = [s for s in states if s in CSV_STATES]
    play_states = [s for s in states if s in PLAYWRIGHT_STATES]

    # ── Run requests-based states in parallel ─────────────────────────────
    if req_states:
        logger.info("── Requests states (%s) — running %d at a time ──",
                    ", ".join(req_states), STATE_THREADS)

        def _scrape_req_state(state):
            fn = REQUESTS_STATES[state]
            return state, scrape_state_threaded(state, fn, dry_run)

        with ThreadPoolExecutor(max_workers=STATE_THREADS) as executor:
            futures = {executor.submit(_scrape_req_state, s): s for s in req_states}
            for future in as_completed(futures):
                state, records = future.result()
                state_counts[state] = len(records)
                with _results_lock:
                    all_raw.extend(records)
                logger.info("✔  %s complete — %d records", state, len(records))

    # ── Run Playwright states sequentially ────────────────────────────────
    if play_states:
        logger.info("── Playwright states (%s) — running sequentially ──",
                    ", ".join(play_states))
        for state in play_states:
            records = scrape_playwright_state(state, dry_run)
            state_counts[state] = len(records)
            all_raw.extend(records)
            logger.info("✔  %s complete — %d records", state, len(records))

    # ── Summary ───────────────────────────────────────────────────────────
    elapsed = time.time() - start_time
    logger.info("─" * 40)
    logger.info("Total raw records : %d  (%.1f min)", len(all_raw), elapsed / 60)
    for st in states:
        logger.info("  %-4s  %d", st, state_counts.get(st, 0))
    logger.info("─" * 40)

    if not all_raw:
        logger.warning("No records collected — nothing to save.")
        return

    saved_path = process_and_save(
        raw_records=all_raw,
        output_path=out_file,
        append_mode=True,
    )
    logger.info("✅  Done in %.1f min — saved to: %s", elapsed / 60, saved_path)


if __name__ == "__main__":
    main()
