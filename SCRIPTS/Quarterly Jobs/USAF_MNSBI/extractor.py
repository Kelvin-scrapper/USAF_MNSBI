"""
extractor.py — Smart, context-based PDF extraction for USAF_MNSBI.

All values are found by scanning for known column headers and row labels.
No page numbers or array indices are hardcoded.
The column layout is driven by map.json.
"""

import os
import re
import json
import csv
import logging
from datetime import datetime

import pdfplumber

import config

logger = logging.getLogger(__name__)

# ── Load column map ───────────────────────────────────────────────────────────

_MAP_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'map.json')

with open(_MAP_PATH, encoding='utf-8') as _f:
    COLUMN_MAP = json.load(_f)

# Hardcoded header rows (derived from map.json — order is canonical)
HEADER_ROW_1 = [''] + [col['code']        for col in COLUMN_MAP]
HEADER_ROW_2 = [''] + [col['description'] for col in COLUMN_MAP]


# ── Helpers ───────────────────────────────────────────────────────────────────

def _normalise_key(key: str) -> str:
    """Lowercase, collapse whitespace, strip punctuation — for fuzzy row matching."""
    return re.sub(r'[^a-z0-9]', '', key.lower())


def _clean(value: str) -> str:
    """Strip $, %, whitespace; drop trailing .0 for whole numbers (e.g. 50.0 -> 50)."""
    v = value.replace('$', '').replace('%', '').strip() if value else ''
    if v.endswith('.0') and v[:-2].lstrip('-').isdigit():
        v = v[:-2]
    return v


def _build_table_lookup(pdf, required_headers: list, section_hint: str = None) -> dict:
    """
    Scan all pages and return the first table whose header row contains
    ALL required_headers. Returns a dict: {row_label: {col_header: value}}.

    If section_hint is given, only pages whose text contains that string
    are considered (speeds up the search and avoids duplicate tables).
    """
    for page in pdf.pages:
        if section_hint:
            text = page.extract_text() or ''
            if section_hint not in text:
                continue

        for table in page.extract_tables():
            if not table:
                continue

            # Find the header row — it may not always be row 0 if there is
            # a spanning title row above it, so scan the first few rows.
            header_row_idx = None
            for ri, row in enumerate(table[:4]):
                cells = [str(c or '').strip() for c in row]
                if all(h in cells for h in required_headers):
                    header_row_idx = ri
                    break

            if header_row_idx is None:
                continue

            headers = [str(c or '').strip() for c in table[header_row_idx]]
            lookup = {}
            for row in table[header_row_idx + 1:]:
                label = str(row[0] or '').strip()
                if not label:
                    continue
                lookup[label] = {
                    headers[i]: _clean(str(row[i] or ''))
                    for i in range(1, len(headers))
                    if i < len(row)
                }

            if lookup:
                # Also index by normalised key for fuzzy fallback
                lookup['__normalised__'] = {
                    _normalise_key(k): k for k in lookup if not k.startswith('__')
                }
                return lookup

    return {}


def _build_asset_mix_policy_lookup(pdf) -> dict:
    """
    The Policy Weight table on the Asset Mix page has headers ['', 'Policy Weight'].
    Returns {row_label: policy_weight_string}.
    """
    for page in pdf.pages:
        text = page.extract_text() or ''
        if 'Asset Mix' not in text:
            continue

        for table in page.extract_tables():
            if not table:
                continue
            headers = [str(c or '').strip() for c in table[0]]
            if 'Policy Weight' in headers and len(table) >= 3:
                pw_idx = headers.index('Policy Weight')
                result = {}
                for row in table[1:]:
                    label = str(row[0] or '').strip()
                    if label and pw_idx < len(row):
                        result[label] = _clean(str(row[pw_idx] or ''))
                if result:
                    return result

    return {}


def _find_pm_market_value_position(pdf) -> int:
    """
    Read the column header row on the Private Markets Investments section
    and return the 0-based index of 'Market Value' among the numeric columns.
    Falls back to index 4 (historically correct) if the header is not found.
    """
    for page in pdf.pages:
        text = page.extract_text() or ''
        if 'Private Markets Investments' not in text:
            continue
        # Header line contains 'Market Value' and sibling column names
        for line in text.split('\n'):
            if 'Market Value' in line and ('Contributions' in line or 'Distributions' in line):
                # Split on whitespace, find position of 'Market Value'
                tokens = line.split()
                for i, tok in enumerate(tokens):
                    if tok == 'Value' and i > 0 and tokens[i - 1] == 'Market':
                        # 'Market Value' spans two tokens — position is i-1
                        mv_pos = i - 1
                        logger.info(f"Detected Market Value column at token index {mv_pos}: {tokens}")
                        return mv_pos
        break  # Only need the first PM Investments page
    logger.warning("Could not detect Market Value column position — defaulting to index 4")
    return 4


def _extract_private_markets_pct(pdf) -> dict:
    """
    Compute each Private Markets sub-category as a % of total invested.

    Strategy:
    1. Read the column header on the Private Markets Investments page to
       dynamically locate the Market Value column — no hardcoded offsets.
    2. Scan every page for a table whose first cell starts with a known
       category name; extract the number at the Market Value column position.
    3. Compute each category's share of the total.
    """
    categories = ['Private Equity', 'Private Credit', 'Real Assets', 'Real Estate']
    market_values = {}

    # Dynamically determine which number in the row string is Market Value
    mv_col_idx = _find_pm_market_value_position(pdf)

    for page in pdf.pages:
        for table in page.extract_tables():
            if not table or not table[0]:
                continue
            first_cell = str(table[0][0] or '').strip()
            for cat in categories:
                if first_cell.startswith(cat) and cat not in market_values:
                    nums = re.findall(r'[\d,]+(?:\.\d+)?', first_cell)
                    nums = [n.replace(',', '') for n in nums]
                    if len(nums) > mv_col_idx:
                        try:
                            market_values[cat] = float(nums[mv_col_idx])
                        except ValueError:
                            logger.warning(f"Could not parse market value for '{cat}'")

        if len(market_values) == len(categories):
            break  # All found — stop scanning

    if not market_values:
        logger.warning("Private Markets detail tables not found — returning NA")
        return {cat: 'NA' for cat in categories}

    total = sum(market_values.values())
    result = {}
    for cat in categories:
        if cat in market_values:
            result[cat] = str(round(market_values[cat] / total * 100))
        else:
            logger.warning(f"Market value not found for '{cat}'")
            result[cat] = 'NA'

    logger.info(f"Private Markets allocation: {result}")
    return result


def _extract_quarter_label(pdf) -> str:
    """
    Scan the first few pages for 'Quarter Ending <date>' and return
    a label like '2025-Q4'.  Raises if not found.
    """
    from dateutil import parser as date_parser

    month_to_q = {1: 1, 2: 1, 3: 1, 4: 2, 5: 2, 6: 2,
                  7: 3, 8: 3, 9: 3, 10: 4, 11: 4, 12: 4}

    for page in pdf.pages[:10]:
        text = page.extract_text() or ''
        match = re.search(r'Quarter\s+Ending\s+(\w+\s+\d{1,2},?\s*\d{4})', text, re.IGNORECASE)
        if match:
            dt = date_parser.parse(match.group(1))
            q = month_to_q[dt.month]
            return f"{dt.year}-Q{q}"

    raise ValueError("Could not find 'Quarter Ending <date>' in PDF")


# ── Main extraction ───────────────────────────────────────────────────────────

def extract(file_path: str) -> dict:
    """
    Parse the PDF and return:
      {
        'quarter': '2025-Q4',
        'data': { <code>: <value_string>, ... }   # keyed by map.json codes
      }
    """
    if not os.path.exists(file_path):
        raise FileNotFoundError(f"PDF not found: {file_path}")

    size = os.path.getsize(file_path)
    if size < 1000:
        raise ValueError(f"File too small ({size} bytes), likely corrupt: {file_path}")

    logger.info(f"Extracting: {os.path.basename(file_path)} ({size:,} bytes)")

    with pdfplumber.open(file_path) as pdf:
        logger.info(f"Pages: {len(pdf.pages)}")

        quarter = _extract_quarter_label(pdf)
        logger.info(f"Quarter: {quarter}")

        # ── Build lookup tables ───────────────────────────────────────────────

        # Asset Mix page: search for the table with "(Millions)" and "Actual Mix"
        asset_mix = _build_table_lookup(
            pdf,
            required_headers=['(Millions)', 'Actual Mix'],
            section_hint='Asset Mix',
        )
        logger.info(f"Asset Mix rows found: {list(asset_mix.keys())}")

        # Asset Mix policy weights (separate table on same page)
        asset_mix_policy = _build_asset_mix_policy_lookup(pdf)
        logger.info(f"Asset Mix policy rows: {list(asset_mix_policy.keys())}")

        # Public Equity performance table (Market Value, Actual Weight, Policy Weight)
        public_equity = _build_table_lookup(
            pdf,
            required_headers=['Market Value', 'Actual Weight', 'Policy Weight'],
            section_hint='Public Equity',
        )
        logger.info(f"Public Equity rows found: {list(public_equity.keys())}")

        # Fixed Income performance table (same header structure, different section)
        fixed_income = _build_table_lookup(
            pdf,
            required_headers=['Market Value', 'Actual Weight', 'Policy Weight'],
            section_hint='Total Fixed Income',
        )
        logger.info(f"Fixed Income rows found: {list(fixed_income.keys())}")

        # Private Markets sub-category allocation %
        pm_pct = _extract_private_markets_pct(pdf)

    # ── Resolve each column from the map ─────────────────────────────────────

    source_dispatch = {
        'asset_mix_level':    (asset_mix,        '(Millions)'),
        'asset_mix_actual':   (asset_mix,        'Actual Mix'),
        'asset_mix_policy':   (asset_mix_policy, None),          # flat dict
        'public_equity_level':  (public_equity,  'Market Value'),
        'public_equity_actual': (public_equity,  'Actual Weight'),
        'public_equity_policy': (public_equity,  'Policy Weight'),
        'fixed_income_level':   (fixed_income,   'Market Value'),
        'fixed_income_actual':  (fixed_income,   'Actual Weight'),
        'fixed_income_policy':  (fixed_income,   'Policy Weight'),
        'private_markets_pct':  (pm_pct,         None),          # flat dict
    }

    data = {}
    for col in COLUMN_MAP:
        code    = col['code']
        source  = col['source']
        row_key = col.get('row_key', '')

        if source == 'static':
            data[code] = col.get('value', 'NA')
            continue

        if source not in source_dispatch:
            logger.warning(f"Unknown source '{source}' for {code}")
            data[code] = 'NA'
            continue

        lookup, col_key = source_dispatch[source]

        # Flat dicts (asset_mix_policy, private_markets_pct) have no nested col
        if col_key is None:
            data[code] = lookup.get(row_key, 'NA')
        else:
            # Exact match first; fall back to normalised key if the row was renamed
            actual_key = row_key
            if row_key not in lookup:
                norm = _normalise_key(row_key)
                norm_map = lookup.get('__normalised__', {})
                if norm in norm_map:
                    actual_key = norm_map[norm]
                    logger.info(f"Fuzzy match: '{row_key}' -> '{actual_key}'")
            row = lookup.get(actual_key, {})
            data[code] = row.get(col_key, 'NA')

        if data[code] == 'NA':
            logger.warning(f"No value found for {code} (source={source}, row={row_key})")

    logger.info(f"Extracted {sum(1 for v in data.values() if v != 'NA')}/{len(data)} values")
    return {'quarter': quarter, 'data': data}


# ── CSV writer ────────────────────────────────────────────────────────────────

def _latest_output_file() -> str | None:
    """Return the most recently created output CSV in OUTPUT_DIR, or None."""
    os.makedirs(config.OUTPUT_DIR, exist_ok=True)
    candidates = [
        f for f in os.listdir(config.OUTPUT_DIR)
        if f.startswith(config.OUTPUT_FILENAME_PREFIX) and f.endswith('.csv')
    ]
    if not candidates:
        return None
    candidates.sort(reverse=True)  # lexicographic sort works on YYYYMMDD_HHMMSS names
    return os.path.join(config.OUTPUT_DIR, candidates[0])


def write_csv(result: dict) -> str:
    """
    Write a new timestamped CSV each run.

    File layout:
      Row 1: field codes   (HEADER_ROW_1)
      Row 2: descriptions  (HEADER_ROW_2)
      Row 3+: quarterly data rows (carried forward from previous file + new/updated row)

    Filename: USAF_MNSBI_DATA_YYYYMMDD_HHMMSS.csv
    """
    os.makedirs(config.OUTPUT_DIR, exist_ok=True)

    ts      = datetime.now().strftime('%Y%m%d_%H%M%S')
    fname   = f"{config.OUTPUT_FILENAME_PREFIX}{ts}.csv"
    out_path = os.path.join(config.OUTPUT_DIR, fname)

    quarter = result['quarter']
    data    = result['data']
    new_row = [quarter] + [data.get(col['code'], 'NA') for col in COLUMN_MAP]

    # Carry forward historical rows from the most recent previous file
    prev_file = _latest_output_file()
    if prev_file:
        with open(prev_file, encoding='utf-8-sig', newline='') as f:
            all_rows = list(csv.reader(f))
        # all_rows[0] and [1] are headers — skip them, keep only data rows
        data_rows = [r for r in all_rows[2:] if r and r[0]]
    else:
        data_rows = []

    # Update existing quarter row or append new one
    replaced = False
    for i, row in enumerate(data_rows):
        if row[0] == quarter:
            data_rows[i] = new_row
            replaced = True
            break
    if not replaced:
        data_rows.append(new_row)

    with open(out_path, 'w', encoding='utf-8-sig', newline='') as f:
        w = csv.writer(f)
        w.writerow(HEADER_ROW_1)
        w.writerow(HEADER_ROW_2)
        w.writerows(data_rows)

    action = 'Updated' if replaced else 'Appended'
    logger.info(f"{action} {quarter} row -> {out_path}")
    return out_path
