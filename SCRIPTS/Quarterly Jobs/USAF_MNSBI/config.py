import os

# ── Paths ─────────────────────────────────────────────────────────────────────
BASE_DIR     = os.path.dirname(os.path.abspath(__file__))
DOWNLOAD_DIR = os.path.join(BASE_DIR, 'downloads')
OUTPUT_DIR   = os.path.join(BASE_DIR, 'output')

# ── Source ────────────────────────────────────────────────────────────────────
BASE_URL = 'https://msbi.us/comprehensive-performance-report'

# ── Browser ───────────────────────────────────────────────────────────────────
# Set env var HEADLESS=false to see the browser window (useful for debugging)
HEADLESS_MODE = os.environ.get('HEADLESS', 'true').lower() not in ('false', '0', 'no')
WAIT_TIMEOUT  = 60  # seconds

# ── Output ────────────────────────────────────────────────────────────────────
OUTPUT_FILENAME_PREFIX = 'USAF_MNSBI_DATA_'  # runtime timestamp appended: USAF_MNSBI_DATA_YYYYMMDD_HHMMSS.csv

# ── Selectors (update here if the site changes) ───────────────────────────────
CPR_SECTION_TEXT = 'Comprehensive Performance Reports Quarter Ending'
YEAR_FILTER_SELECTOR = '.field > div:nth-child(2)'
PARAGRAPH_SELECTOR   = '.paragraph.paragraph--type--bp-simple'
