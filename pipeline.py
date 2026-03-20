"""
pipeline.py — Filter, Score & Write to Excel
=============================================
Takes raw scraper output (list of dicts), applies:
  1. De-duplication
  2. Exclusion filter (nonprofits, schools, childcare …)
  3. Quality scoring
  4. Appends rows to the master Excel file

Usage:
    from pipeline import process_and_save
    process_and_save(raw_records, output_path="Knowledge_Industry_Master_Dataset.xlsx")
"""

import re
import logging
from pathlib import Path
from datetime import datetime

import openpyxl
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side

logger = logging.getLogger(__name__)

# ─── Config ───────────────────────────────────────────────────────────────────
EXCLUDE_TERMS = [
    "SCHOOL", "UNIVERSITY", "COLLEGE", "NONPROFIT", "NON-PROFIT",
    "CHURCH", "MINISTRY", "DAYCARE", "CHILD CARE", "CHILDCARE",
    "PRESCHOOL", "PRE-SCHOOL", "TUTORING", "MONTESSORI",
    "HEAD START", "CHARTER SCHOOL", "PUBLIC SCHOOL", "DISTRICT",
    "GOVERNMENT", "DEPT OF", "DEPARTMENT OF",
]

HIGH_VALUE_TERMS = [
    "IT", "CYBER", "TECH", "HEALTH", "MEDICAL", "COMPLIANCE",
    "HIPAA", "OSHA", "CLINICAL", "CERTIFICATION", "CERT",
]

KNOWLEDGE_TERMS = [
    "TRAINING", "LEARNING", "ACADEMY", "INSTITUTE", "CERTIFICATION",
    "EDUCATION", "WORKFORCE", "PROFESSIONAL", "SKILLS", "DEVELOPMENT",
    "COACHING", "SEMINAR", "BOOTCAMP", "BOOT CAMP",
]

thin  = Side(style="thin",   color="BBBBBB")
med   = Side(style="medium", color="1F3864")
border = Border(left=thin, right=thin, top=thin, bottom=thin)

COLORS = {
    "header_bg": "2F5496", "header_fg": "FFFFFF",
    "stripe":    "EBF3FB", "white":     "FFFFFF",
    "keep":      "E2EFDA", "review":    "FFF2CC",
    "remove":    "FFDCD5", "highlight": "FFFF99",
}


def _fill(hex_color: str) -> PatternFill:
    return PatternFill("solid", start_color=hex_color, fgColor=hex_color)


def _is_excluded(name: str) -> bool:
    upper = name.upper()
    return any(term in upper for term in EXCLUDE_TERMS)


def _is_knowledge_industry(name: str) -> bool:
    upper = name.upper()
    return any(term in upper for term in KNOWLEDGE_TERMS)


def _score(record: dict) -> int:
    """
    Compute a quality score 0–10.
      Base 5  : any knowledge-industry company
      +2      : incorporated before 2005 (PE retirement thesis)
      +1      : high-value vertical (IT/Cyber/Health/Compliance)
      +1      : active status confirmed
      +1      : has website populated
    """
    score = 5

    year_raw = str(record.get("inc_year", ""))
    m = re.search(r"\d{4}", year_raw)
    if m and int(m.group()) < 2005:
        score += 2

    name = record.get("company_name", "").upper()
    if any(t in name for t in HIGH_VALUE_TERMS):
        score += 1

    if "active" in str(record.get("status", "")).lower():
        score += 1

    if record.get("website", "").strip():
        score += 1

    return min(score, 10)


def _keep_label(score: int) -> str:
    if score >= 6:        # base 5 + active status = 6 is good enough to keep
        return "✅ Keep"
    if score >= 4:
        return "⚠ Review"
    return "❌ Remove"


def _phase2_label(score: int) -> str:
    return "✅ Ready" if score >= 7 else "Pending"   # Phase II still needs 7+


def _pre2005_label(record: dict) -> str:
    year_raw = str(record.get("inc_year", ""))
    m = re.search(r"\d{4}", year_raw)
    if m and int(m.group()) < 2005:
        return "✅ YES"
    return "No"


def deduplicate(records: list[dict]) -> list[dict]:
    """Remove duplicate companies by (company_name, state) key."""
    seen: set[str] = set()
    unique = []
    for rec in records:
        key = (
            re.sub(r"\s+", " ", rec.get("company_name", "").upper().strip()),
            rec.get("state", "").upper().strip(),
        )
        if key not in seen:
            seen.add(key)
            unique.append(rec)
    logger.info("Dedup: %d → %d records", len(records), len(unique))
    return unique


def filter_records(records: list[dict]) -> tuple[list[dict], list[dict]]:
    """
    Split records into (kept, removed).
    Kept = passes exclusion filter AND is knowledge industry.
    """
    kept, removed = [], []
    for rec in records:
        name = rec.get("company_name", "")
        if _is_excluded(name):
            rec["remove_reason"] = "Excluded keyword in name"
            removed.append(rec)
        elif not _is_knowledge_industry(name):
            rec["remove_reason"] = "Not knowledge industry"
            removed.append(rec)
        else:
            kept.append(rec)
    logger.info("Filter: %d kept, %d removed", len(kept), len(removed))
    return kept, removed


def score_records(records: list[dict]) -> list[dict]:
    """Attach score, keep_label, phase2_label, pre2005 to each record."""
    for rec in records:
        s = _score(rec)
        rec["quality_score"] = f"{s}/10"
        rec["keep_remove"]   = _keep_label(s)
        rec["phase2_ready"]  = _phase2_label(s)
        rec["pre2005"]       = _pre2005_label(rec)
        rec["_score_int"]    = s
    return records


def process_and_save(
    raw_records: list[dict],
    output_path: str = "Knowledge_Industry_Master_Dataset.xlsx",
    sheet_name:  str = "Master Dataset",
    append_mode: bool = True,
) -> str:
    """
    Full pipeline: dedup → filter → score → write Excel.

    Args:
        raw_records  : Output from any scraper.
        output_path  : Path to existing or new master Excel file.
        sheet_name   : Target worksheet name.
        append_mode  : If True, append to existing rows; otherwise overwrite.

    Returns:
        Path to saved file.
    """
    path = Path(output_path)

    # ── Step 1: clean ────────────────────────────────────────────────────
    records = deduplicate(raw_records)
    kept, removed = filter_records(records)
    kept = score_records(kept)
    logger.info("Pipeline: %d records ready for Excel", len(kept))

    # ── Step 2: load workbook ────────────────────────────────────────────
    if path.exists() and append_mode:
        wb = openpyxl.load_workbook(path)
        if sheet_name in wb.sheetnames:
            ws = wb[sheet_name]
            # Find last real data row — skip summary/totals rows at bottom
            start_row = 3
            for row in range(ws.max_row, 2, -1):
                val = ws.cell(row, 1).value
                if val and not any(
                    skip in str(val).upper()
                    for skip in ("TOTAL", "←", "COUNT", "SUMMARY")
                ):
                    start_row = row + 1
                    break
        else:
            ws = wb.create_sheet(sheet_name)
            start_row = 3
            _write_headers(ws)
    else:
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = sheet_name
        _write_title_and_headers(ws)
        start_row = 3

    # ── Step 3: write rows ───────────────────────────────────────────────
    for i, rec in enumerate(kept):
        row = start_row + i
        bg = COLORS["stripe"] if row % 2 == 0 else COLORS["white"]

        # Color override for keep/remove
        keep = rec["keep_remove"]
        if "Keep"   in keep: bg = COLORS["keep"]
        elif "Review" in keep: bg = COLORS["review"]

        values = [
            rec.get("company_name", ""),
            rec.get("city", ""),
            rec.get("state", ""),
            rec.get("inc_year", ""),
            rec.get("agent", ""),
            rec.get("website", ""),
            rec.get("entity_type") or rec.get("industry", ""),
            rec.get("source", "SoS Registry"),
            rec.get("employees", ""),
            rec["pre2005"],
            rec["quality_score"],
            rec["keep_remove"],
            rec["phase2_ready"],
            rec.get("notes", ""),
        ]

        for col_idx, val in enumerate(values, 1):
            c = ws.cell(row=row, column=col_idx, value=val)
            c.font      = Font(name="Arial", size=10)
            c.fill      = _fill(COLORS["highlight"] if col_idx == 10 and "YES" in str(val) else bg)
            c.border    = border
            c.alignment = Alignment(
                horizontal="center" if col_idx in (3, 4, 9, 10, 11, 12, 13) else "left",
                vertical="center",
                wrap_text=True,
            )
        ws.row_dimensions[row].height = 20

    # ── Step 4: save ─────────────────────────────────────────────────────
    wb.save(str(path))
    logger.info("Saved %d records to %s", len(kept), path)

    # Summary
    keeps   = sum(1 for r in kept if "Keep"   in r["keep_remove"])
    reviews = sum(1 for r in kept if "Review" in r["keep_remove"])
    print(f"\n{'─'*55}")
    print(f"  Pipeline complete — {datetime.now():%Y-%m-%d %H:%M}")
    print(f"  Raw input    : {len(raw_records):>5}")
    print(f"  After dedup  : {len(records):>5}")
    print(f"  Removed      : {len(removed):>5}")
    print(f"  Kept         : {len(kept):>5}  (✅ {keeps} keep  ⚠ {reviews} review)")
    print(f"  Output file  : {path}")
    print(f"{'─'*55}\n")

    return str(path)


# ─── Header helpers ───────────────────────────────────────────────────────────
COLUMNS = [
    ("Company Name",            22),
    ("HQ City",                 16),
    ("State",                    8),
    ("Incorporation Year",      10),
    ("Registered Agent / Owner",22),
    ("Website",                 26),
    ("Industry / Keyword",      20),
    ("Source",                  14),
    ("Employee Est.",           10),
    ("Founded Pre-2005?",       12),
    ("Quality Score",           10),
    ("Keep / Remove",           12),
    ("Phase II Ready",          12),
    ("Notes",                   30),
]


def _write_headers(ws) -> None:
    from openpyxl.utils import get_column_letter
    for col_idx, (label, width) in enumerate(COLUMNS, 1):
        c = ws.cell(row=2, column=col_idx, value=label)
        c.font      = Font(name="Arial", size=10, bold=True, color=COLORS["header_fg"])
        c.fill      = _fill(COLORS["header_bg"])
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        c.border    = border
        ws.column_dimensions[get_column_letter(col_idx)].width = width
    ws.row_dimensions[2].height = 36


def _write_title_and_headers(ws) -> None:
    from openpyxl.utils import get_column_letter
    ws.merge_cells("A1:N1")
    ws["A1"] = "🎓  KNOWLEDGE INDUSTRY — MASTER LEAD DATASET  |  Phase I Collection"
    ws["A1"].font      = Font(name="Arial", size=14, bold=True, color="FFFFFF")
    ws["A1"].fill      = _fill("1F3864")
    ws["A1"].alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    ws.row_dimensions[1].height = 32
    ws.sheet_view.showGridLines = False
    ws.freeze_panes = "A3"
    _write_headers(ws)
