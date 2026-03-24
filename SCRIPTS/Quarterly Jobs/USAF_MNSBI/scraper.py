import os
import re
import sys
import time
import logging
import subprocess

import config

logger = logging.getLogger(__name__)


def get_chrome_version():
    """Detect Chrome major version — works on Windows (dev) and Linux (Docker)."""
    if sys.platform == 'win32':
        try:
            import winreg
            key = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                 r'Software\Google\Chrome\BLBeacon')
            return winreg.QueryValueEx(key, 'version')[0].split('.')[0]
        except Exception:
            pass
    for cmd in ['google-chrome', 'google-chrome-stable', 'chromium', 'chromium-browser']:
        try:
            out = subprocess.check_output([cmd, '--version'],
                                          stderr=subprocess.DEVNULL).decode()
            return out.strip().split()[-1].split('.')[0]
        except Exception:
            continue
    return None


def _parse_pdf_links(page):
    """
    Scan all links on the page for PDF entries with parseable dates.
    Returns list of (datetime, locator, link_text) sorted newest first.
    """
    from dateutil import parser as date_parser

    all_links = page.get_by_role('link').all()
    pdf_links = []
    for link in all_links:
        text = link.inner_text().strip()
        if '(pdf)' not in text.lower():
            continue
        date_str = re.sub(r'\(pdf\)', '', text, flags=re.IGNORECASE).strip()
        try:
            dt = date_parser.parse(date_str)
            pdf_links.append((dt, link, text))
        except Exception:
            pass

    pdf_links.sort(key=lambda x: x[0], reverse=True)
    return pdf_links


def try_direct_download():
    """
    Attempt download via requests + BeautifulSoup (fastest, no JS).
    Returns local file path on success, None on failure.
    """
    import requests
    from bs4 import BeautifulSoup
    from urllib.parse import urljoin
    from dateutil import parser as date_parser

    try:
        logger.info("Direct: fetching page HTML")
        resp = requests.get(config.BASE_URL, timeout=30)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, 'lxml')

        pdf_links = []
        for a in soup.find_all('a', href=True):
            text = a.get_text(strip=True)
            href = a['href']
            if '(pdf)' not in text.lower() and not href.lower().endswith('.pdf'):
                continue
            date_str = re.sub(r'\(pdf\)', '', text, flags=re.IGNORECASE).strip()
            try:
                dt = date_parser.parse(date_str)
                pdf_links.append((dt, href, text))
            except Exception:
                pass

        if not pdf_links:
            logger.warning("Direct: no PDF links found in static HTML (page likely JS-rendered)")
            return None

        pdf_links.sort(key=lambda x: x[0], reverse=True)
        best_dt, href, link_text = pdf_links[0]
        url = href if href.startswith('http') else urljoin(config.BASE_URL, href)
        logger.info(f"Direct: downloading '{link_text}' from {url}")

        r = requests.get(url, timeout=60)
        r.raise_for_status()

        filename = url.split('/')[-1].split('?')[0] or 'USAF_MNSBI.pdf'
        file_path = os.path.join(config.DOWNLOAD_DIR, filename)
        with open(file_path, 'wb') as f:
            f.write(r.content)

        logger.info(f"Direct: saved to {file_path}")
        return file_path

    except Exception as e:
        logger.warning(f"Direct download failed: {e}")
        return None


def try_playwright_download():
    """
    Attempt download via Playwright Chromium.
    Dynamically selects the most recent year and most recent PDF.
    Returns local file path on success, None on failure.
    """
    try:
        from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout
    except ImportError:
        logger.warning("Playwright not available")
        return None

    os.makedirs(config.DOWNLOAD_DIR, exist_ok=True)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=config.HEADLESS_MODE)
        context = browser.new_context(accept_downloads=True)
        page = context.new_page()
        page.set_default_timeout(config.WAIT_TIMEOUT * 1000)

        try:
            logger.info(f"Playwright: navigating to {config.BASE_URL}")
            page.goto(config.BASE_URL, wait_until='networkidle')

            # 1. Expand the CPR section
            logger.info("Playwright: expanding CPR section")
            page.get_by_text(config.CPR_SECTION_TEXT).first.click()
            page.wait_for_timeout(1500)

            # 2. Open the year filter
            logger.info("Playwright: opening year filter")
            page.locator(config.YEAR_FILTER_SELECTOR).first.click()
            page.wait_for_timeout(1000)

            # 3. Collect all year buttons and pick the most recent
            year_buttons = page.get_by_role('button').all()
            years = []
            for btn in year_buttons:
                text = btn.inner_text().strip()
                match = re.match(r'^(\d{4})', text)
                if match:
                    years.append((int(match.group(1)), btn))

            if not years:
                logger.error("Playwright: no year buttons found")
                return None

            years.sort(key=lambda x: x[0], reverse=True)
            selected_year = years[0][0]
            logger.info(f"Playwright: selecting year {selected_year}")
            years[0][1].click()
            page.wait_for_timeout(1500)

            # 4. Expand the first paragraph section
            logger.info("Playwright: expanding paragraph section")
            page.locator(config.PARAGRAPH_SELECTOR).first.click()
            page.wait_for_timeout(1000)

            # 5. Find all PDF links and pick the most recent by date
            pdf_links = _parse_pdf_links(page)
            if not pdf_links:
                logger.error("Playwright: no PDF links found after expanding sections")
                _save_debug_screenshot(page, 'no_pdf_links')
                return None

            best_dt, best_link, link_text = pdf_links[0]
            logger.info(f"Playwright: downloading '{link_text}' (date: {best_dt.date()})")

            with page.expect_download(timeout=config.WAIT_TIMEOUT * 1000) as dl_info:
                best_link.click()
            download = dl_info.value

            filename = download.suggested_filename or f'USAF_MNSBI_{selected_year}.pdf'
            file_path = os.path.join(config.DOWNLOAD_DIR, filename)
            download.save_as(file_path)
            logger.info(f"Playwright: saved to {file_path}")
            return file_path

        except PWTimeout as e:
            logger.error(f"Playwright timeout: {e}")
            _save_debug_screenshot(page, 'timeout')
            return None
        except Exception as e:
            logger.error(f"Playwright error: {e}")
            _save_debug_screenshot(page, 'error')
            return None
        finally:
            browser.close()


def try_selenium_download():
    """
    Attempt download via undetected_chromedriver (last resort).
    Returns local file path on success, None on failure.
    """
    try:
        import undetected_chromedriver as uc
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support.ui import WebDriverWait
        from selenium.webdriver.support import expected_conditions as EC
        from dateutil import parser as date_parser
    except ImportError:
        logger.warning("undetected_chromedriver not available")
        return None

    options = uc.ChromeOptions()
    prefs = {'download.default_directory': config.DOWNLOAD_DIR,
             'download.prompt_for_download': False}
    options.add_experimental_option('prefs', prefs)
    if config.HEADLESS_MODE:
        options.add_argument('--headless=new')
    options.add_argument('--no-sandbox')
    options.add_argument('--disable-dev-shm-usage')

    driver = None
    try:
        driver = uc.Chrome(options=options)
        wait = WebDriverWait(driver, config.WAIT_TIMEOUT)

        logger.info(f"Selenium: navigating to {config.BASE_URL}")
        driver.get(config.BASE_URL)

        # Expand CPR section
        cpr = wait.until(EC.element_to_be_clickable(
            (By.XPATH, f"//*[contains(text(), '{config.CPR_SECTION_TEXT}')]")))
        cpr.click()
        time.sleep(1.5)

        # Open year filter
        year_filter = driver.find_element(By.CSS_SELECTOR, config.YEAR_FILTER_SELECTOR)
        year_filter.click()
        time.sleep(1)

        # Find year buttons and select most recent
        buttons = driver.find_elements(By.TAG_NAME, 'button')
        years = []
        for btn in buttons:
            text = btn.text.strip()
            match = re.match(r'^(\d{4})', text)
            if match:
                years.append((int(match.group(1)), btn))

        if not years:
            logger.error("Selenium: no year buttons found")
            return None

        years.sort(key=lambda x: x[0], reverse=True)
        selected_year = years[0][0]
        logger.info(f"Selenium: selecting year {selected_year}")
        years[0][1].click()
        time.sleep(1.5)

        # Expand paragraph
        para = driver.find_element(By.CSS_SELECTOR, config.PARAGRAPH_SELECTOR)
        para.click()
        time.sleep(1)

        # Find most recent PDF link
        links = driver.find_elements(By.TAG_NAME, 'a')
        pdf_links = []
        for link in links:
            text = link.text.strip()
            if '(pdf)' not in text.lower():
                continue
            date_str = re.sub(r'\(pdf\)', '', text, flags=re.IGNORECASE).strip()
            try:
                dt = date_parser.parse(date_str)
                pdf_links.append((dt, link, text))
            except Exception:
                pass

        if not pdf_links:
            logger.error("Selenium: no PDF links found")
            return None

        pdf_links.sort(key=lambda x: x[0], reverse=True)
        best_dt, best_link, link_text = pdf_links[0]
        logger.info(f"Selenium: clicking '{link_text}' (date: {best_dt.date()})")
        best_link.click()

        # Wait for download to complete
        time.sleep(5)
        pdf_files = [f for f in os.listdir(config.DOWNLOAD_DIR) if f.endswith('.pdf')]
        if not pdf_files:
            logger.error("Selenium: no PDF found in download dir after click")
            return None

        pdf_files_full = [os.path.join(config.DOWNLOAD_DIR, f) for f in pdf_files]
        latest = max(pdf_files_full, key=os.path.getmtime)
        logger.info(f"Selenium: downloaded to {latest}")
        return latest

    except Exception as e:
        logger.error(f"Selenium error: {e}")
        return None
    finally:
        if driver:
            try:
                driver.quit()
            except Exception:
                pass


def _save_debug_screenshot(page, label: str):
    """Save a screenshot to the download dir for debugging."""
    try:
        path = os.path.join(config.DOWNLOAD_DIR, f'debug_{label}.png')
        page.screenshot(path=path)
        logger.info(f"Debug screenshot saved: {path}")
    except Exception:
        pass


def download():
    """
    Try each download strategy in order. Returns local file path or raises.
    """
    os.makedirs(config.DOWNLOAD_DIR, exist_ok=True)

    logger.info("Trying direct download...")
    path = try_direct_download()
    if path:
        return path

    logger.info("Trying Playwright...")
    path = try_playwright_download()
    if path:
        return path

    logger.info("Trying Selenium...")
    path = try_selenium_download()
    if path:
        return path

    raise RuntimeError("All download strategies failed")
