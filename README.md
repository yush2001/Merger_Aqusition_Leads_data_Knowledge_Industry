# SoS Knowledge-Industry Scraper

A multi-threaded scraper that collects training, certification, and education companies from state Secretary of State (SoS) business registries. Data is filtered, scored, and written to an Excel dataset.

---

## Features

- **10 State Support**: FL, NC, GA, VA, TX, MD, DC, SC, TN, KY
- **Multi-threaded**: Parallel keyword searches within each state
- **Playwright + requests**: Handles both JS-rendered and traditional HTML portals
- **Smart filtering**: Removes irrelevant entities (schools, nonprofits, churches)
- **Quality scoring**: Ranks companies by industry relevance and data quality
- **Excel output**: Appends results to master dataset with deduplication

---

## Project Structure

```
sos_scraper/
├── run_all.py                    # Master orchestrator
├── pipeline.py                   # Dedup · filter · score · Excel writer
├── requirements.txt
├── README.md
├── .gitignore
└── scrapers/
    ├── __init__.py
    ├── fl_sunbiz.py             # Florida (requests + BeautifulSoup)
    ├── nc_sos.py                # North Carolina (requests + BeautifulSoup)
    ├── tx_comptroller.py        # Texas (Playwright)
    ├── dc_open_data.py          # DC (Open Data API)
    ├── ga_sos.py                # Georgia
    └── playwright_scrapers.py    # MD, SC, KY, and others (Playwright)
```

---

## Setup

### 1. Clone the repository
```bash
git clone <repo-url>
cd sos_scraper
```

### 2. Create virtual environment
```bash
python -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate
```

### 3. Install dependencies
```bash
pip install -r requirements.txt
```

### 4. Install Playwright browser
```bash
playwright install chromium
```

---

## Usage

### Scrape all states
```bash
python run_all.py
```

### Scrape specific states
```bash
python run_all.py --states FL NC GA TX
```

### Dry run (test without HTTP requests)
```bash
python run_all.py --dry-run
```

### Custom output file
```bash
python run_all.py --output /path/to/dataset.xlsx
```

---

## State Portals

| State | Method | Portal URL |
|-------|--------|------------|
| FL | requests + BeautifulSoup | https://search.sunbiz.org |
| NC | requests + BeautifulSoup | https://www.sosnc.gov |
| GA | Playwright | https://ecorp.sos.ga.gov/BusinessSearch |
| VA | Playwright | https://cis.scc.virginia.gov |
| TX | Playwright | https://mycpa.cpa.state.tx.us/coa/ |
| MD | Playwright | https://egov.maryland.gov/BusinessExpress |
| DC | API | https://opendata.dc.gov |
| SC | Playwright | https://businessfilings.sc.gov |
| TN | Playwright | https://tnbear.tn.gov |
| KY | Playwright | https://sosbes.sos.ky.gov/BusSearchNProfile/search.aspx |

---

## Search Keywords

```
Training · Academy · Certification · Learning · Institute
Workforce · Professional Development
```

---

## Filtering Logic

**Records are REMOVED if name contains:**
- SCHOOL, UNIVERSITY, COLLEGE, NONPROFIT, NON-PROFIT
- CHURCH, MINISTRY, DAYCARE, CHILDCARE, PRESCHOOL
- TUTORING, MONTESSORI, HEAD START, CHARTER, DISTRICT

**Records are KEPT if name contains at least one of:**
- TRAINING, LEARNING, ACADEMY, INSTITUTE, CERTIFICATION
- EDUCATION, WORKFORCE, PROFESSIONAL, SKILLS, DEVELOPMENT

---

## Quality Scoring (0–10)

| Criterion | Points |
|-----------|--------|
| Base score (knowledge industry) | 5 |
| Founded before 2005 | +2 |
| High-value vertical (IT/Cyber/Health/Compliance) | +1 |
| Status = Active | +1 |
| Website populated | +1 |

**Scoring Results:**
- Score ≥ 7: ✅ **Keep** (Phase II Ready)
- Score 5–6: ⚠️ **Review**
- Score < 5: ❌ **Remove**

---

## Troubleshooting

### Playwright timeout errors
Some portals are slow. Edit `playwright_scrapers.py`:
```python
await page.wait_for_load_state("networkidle", timeout=45_000)
```

### Site blocking / CAPTCHA
- Increase `DELAY` in `run_all.py` from 2.5 to 5+ seconds
- Run one state at a time with longer pauses between runs
- Some states (DC, TN) have CAPTCHA protection and may not work

### Selector changes
State portals redesign their HTML periodically. To fix:
1. Open the portal in Chrome DevTools (F12)
2. Inspect the results table HTML
3. Update CSS selectors in `STATE_CONFIG` inside `playwright_scrapers.py`

### MD/GA require non-headless mode
These states detect headless browsers. The scraper automatically runs them in visible mode.

---

## Contributing

1. Fork the repository
2. Create a feature branch (`git checkout -b feature/state-XYZ`)
3. Commit your changes (`git commit -m 'Add scraper for state XYZ'`)
4. Push to the branch (`git push origin feature/state-XYZ`)
5. Open a Pull Request

---

## License

MIT License
