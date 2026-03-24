#!/usr/bin/env python3
"""
USAF_MNSBI — entry point.
Downloads the latest Comprehensive Performance Report PDF from msbi.us,
extracts quarterly data using map.json, and appends a row to the output CSV.
"""

import sys
import logging

import config
from scraper import download
from extractor import extract, write_csv


def main() -> int:
    """Run the full pipeline. Returns 0 on success, 1 on failure."""
    logging.basicConfig(
        stream=sys.stdout,
        level=logging.INFO,
        format='%(asctime)s [%(levelname)s] %(message)s',
        datefmt='%Y-%m-%d %H:%M:%S',
    )

    headless_label = 'headless' if config.HEADLESS_MODE else 'visible'
    logging.info(f"=== USAF_MNSBI pipeline started (browser: {headless_label}) ===")

    try:
        logging.info("Step 1: Downloading latest Comprehensive Performance Report PDF...")
        file_path = download()

        logging.info("Step 2: Extracting data from PDF...")
        result = extract(file_path)

        if not result or not result.get('data'):
            logging.error("No data extracted — aborting")
            return 1

        logging.info("Step 3: Writing output CSV...")
        write_csv(result)

        logging.info(f"=== USAF_MNSBI pipeline completed successfully ({result['quarter']}) ===")
        return 0

    except Exception as e:
        logging.exception(f"Pipeline failed: {e}")
        return 1


if __name__ == '__main__':
    sys.exit(main())
