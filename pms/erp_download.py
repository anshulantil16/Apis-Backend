"""Download the ERP's customer list as Excel, the way a person does it by hand.

The ERP is Dynamics 365 Business Central (web client, username + password
sign-in). It offers no API we hold a key for, so this drives a real browser
with Selenium:

    1. open ERP_URL, which redirects to /SignIn
    2. fill UserName / Password from .env and press Sign in
    3. search bar -> "customer list" -> open the Customer List page
    4. Share icon -> "Open in Excel", and wait for the .xlsx to land

Settings, all read from .env:

    ERP_URL            the client link, e.g.
                       https://erp.apisindia.com/APISLIVE25/?company=APIS%20-%20Live&dc=0
    ERP_USERNAME       the ERP sign-in name
    ERP_PASSWORD       its password
    ERP_SEARCH_TEXT    optional, default "customer list"
    ERP_SEARCH_RESULT  optional, default "Customer List" (under Pages and Tasks)

The password is only ever typed into the ERP's own sign-in box. It is never
printed, logged or written to a screenshot (screenshots are taken only after
the sign-in page is gone).

Business Central draws its pages inside an iframe and builds them with
JavaScript after load, so every lookup here searches the top document and
each frame, and waits rather than assuming the page is ready.
"""
import os
import shutil
import tempfile
import time
from pathlib import Path

DEFAULT_URL = 'https://erp.apisindia.com/APISLIVE25/?company=APIS%20-%20Live&dc=0'
SEARCH_TEXT = 'customer list'    # typed into the search bar
SEARCH_RESULT = 'Customer List'  # the page to open from the results
WAIT = 60            # seconds for a page or control to appear
DOWNLOAD_WAIT = 180  # a big customer list takes a while to build on the server


class ErpError(Exception):
    """Something a person can act on: bad sign-in, a control not found, no file."""


def settings_from_env():
    user = os.getenv('ERP_USERNAME', '').strip()
    pwd = os.getenv('ERP_PASSWORD', '')
    if not user or not pwd:
        raise ErpError('ERP_USERNAME and ERP_PASSWORD must be set in .env.')
    return {
        'url': os.getenv('ERP_URL', '').strip() or DEFAULT_URL,
        'user': user,
        'password': pwd,
        'search': os.getenv('ERP_SEARCH_TEXT', '').strip() or SEARCH_TEXT,
        'result': os.getenv('ERP_SEARCH_RESULT', '').strip() or SEARCH_RESULT,
    }


def _driver(download_dir, headless=True):
    from selenium import webdriver

    opts = webdriver.ChromeOptions()
    if headless:
        opts.add_argument('--headless=new')
    opts.add_argument('--window-size=1920,1080')  # wide, so Share is not folded into "..."
    # Keep Chrome from fetching anything of its own in the background (see
    # the staging folder in download_customer_list).
    opts.add_argument('--disable-component-update')
    opts.add_argument('--disable-background-networking')
    opts.add_argument('--disable-features=OptimizationGuideModelDownloading,'
                      'OptimizationHintsFetching,OptimizationTargetPrediction,OptimizationHints')
    opts.add_argument('--disable-extensions')
    opts.add_argument('--no-first-run')
    opts.add_argument('--no-default-browser-check')
    if os.name != 'nt':
        # Needed when run as root on a Linux server; on Windows it only makes
        # Chrome less stable.
        opts.add_argument('--no-sandbox')
        opts.add_argument('--disable-dev-shm-usage')
        opts.add_argument('--disable-gpu')
    opts.add_experimental_option('prefs', {
        'download.default_directory': str(download_dir),
        'download.prompt_for_download': False,
        'download.directory_upgrade': True,
        'safebrowsing.enabled': True,
    })
    drv = webdriver.Chrome(options=opts)  # Selenium Manager fetches the matching driver
    # Headless Chrome ignores the download prefs on some versions; this does not.
    try:
        drv.execute_cdp_cmd('Browser.setDownloadBehavior',
                            {'behavior': 'allow', 'downloadPath': str(download_dir)})
    except Exception:
        pass
    return drv


def _frames_walk(drv, depth=0):
    """Yield once per document: the top one, then each iframe (two levels deep).
    The driver is switched into that document while the caller runs."""
    from selenium.webdriver.common.by import By

    yield
    if depth >= 2:
        return
    count = len(drv.find_elements(By.TAG_NAME, 'iframe'))
    for i in range(count):
        frames = drv.find_elements(By.TAG_NAME, 'iframe')
        if i >= len(frames):
            break
        try:
            drv.switch_to.frame(frames[i])
        except Exception:
            continue
        yield from _frames_walk(drv, depth + 1)
        drv.switch_to.parent_frame()


def _find(drv, xpaths, timeout=WAIT, visible=True):
    """First element matching any xpath, in any frame. The driver is left
    switched into the frame that holds it, so it can be clicked."""
    from selenium.webdriver.common.by import By

    if isinstance(xpaths, str):
        xpaths = [xpaths]
    end = time.time() + timeout
    while time.time() < end:
        drv.switch_to.default_content()
        for _ in _frames_walk(drv):
            for xp in xpaths:
                for el in drv.find_elements(By.XPATH, xp):
                    try:
                        if not visible or el.is_displayed():
                            return el
                    except Exception:
                        continue
        drv.switch_to.default_content()
        time.sleep(1)
    return None


def _click(drv, el):
    try:
        el.click()
    except Exception:
        drv.execute_script('arguments[0].click();', el)


def _sign_in(drv, cfg):
    from selenium.webdriver.common.by import By

    drv.get(cfg['url'])
    box = _find(drv, "//input[@id='UserName']", timeout=WAIT)
    if box is None:
        raise ErpError('The ERP sign-in page did not appear (is the ERP reachable from here?).')
    box.clear()
    box.send_keys(cfg['user'])
    pw = drv.find_element(By.ID, 'Password')
    pw.clear()
    pw.send_keys(cfg['password'])
    _click(drv, drv.find_element(By.ID, 'submitButton'))

    end = time.time() + WAIT
    while time.time() < end:
        drv.switch_to.default_content()
        if '/signin' not in drv.current_url.lower():
            return
        err = drv.find_elements(By.CSS_SELECTOR, '.validation-summary-errors, .field-validation-error')
        msg = ' '.join(e.text.strip() for e in err if e.text.strip())
        if msg:
            raise ErpError(f'ERP refused the sign-in: {msg}')
        time.sleep(1)
    raise ErpError('Still on the ERP sign-in page after signing in - check ERP_USERNAME / ERP_PASSWORD.')


SHARE = [
    # The list opens as a popup over the home page; its own Share comes first.
    "//*[@role='dialog']//button[contains(@id,'share-button')]",
    # BC 2025: <button id="b0_share-button" title="Share this page with other users or apps">
    "//button[contains(@id,'share-button')]",
    "//button[@aria-label='Share' or @title='Share' or starts-with(@title,'Share this page')]",
    "//*[@role='button' or @role='menuitem'][@aria-label='Share' or @title='Share']",
]
# The "About customers" teaching tip can sit on top of the page and take the
# first click; its close button is an X in a callout.
TIP_CLOSE = [
    "//*[contains(@class,'ms-TeachingBubble') or contains(@class,'ms-Callout')]"
    "//button[@aria-label='Close' or @title='Close']",
]
OPEN_IN_EXCEL = [
    "//*[@role='menuitem' or self::button or self::a][.//*[normalize-space(text())='Open in Excel']"
    " or normalize-space(text())='Open in Excel' or @aria-label='Open in Excel' or @title='Open in Excel']",
    "//*[normalize-space(text())='Open in Excel']",
]


SEARCH_BUTTON = "//button[@aria-label='Search' or @title='Search']"
SEARCH_BOX = ("//input[@type='text' or @type='search']"
              "[ancestor::*[contains(normalize-space(.),'Tell me what you want to do')]]")


def _result_link(name):
    # The hit under "Go to Pages and Tasks", not the report of the same name
    # further down under "Go to Reports and Analysis".
    return (f"//*[normalize-space(text())='Go to Pages and Tasks']"
            f"/following::*[normalize-space(text())='{name}'][1]")


def _open_customers(drv, cfg):
    """Search bar -> type "customer list" -> open the Customer List page, as a
    person does. That is the ERP's own customer page (50042, with address and
    licence columns), not the standard Customers list (22)."""
    btn = _find(drv, SEARCH_BUTTON, timeout=WAIT)
    if btn is None:
        raise ErpError('Signed in, but the ERP search bar (magnifier, top right) was not found.')
    _click(drv, btn)
    box = _find(drv, SEARCH_BOX, timeout=20)
    if box is None:
        raise ErpError('Clicked the search icon, but the "Tell me what you want to do" box did not open.')
    box.send_keys(cfg['search'])
    link = _find(drv, _result_link(cfg['result']), timeout=30)
    if link is None:
        raise ErpError(f'Searched "{cfg["search"]}", but "{cfg["result"]}" was not under Pages and Tasks.')
    _click(drv, link)
    # The list is ready once its action bar (with Share) has been drawn.
    share = _find(drv, SHARE, timeout=WAIT * 2)
    if share is None:
        raise ErpError(f'"{cfg["result"]}" opened but no Share button was found on it.')
    return share


def _wait_for_file(download_dir, started, timeout=DOWNLOAD_WAIT):
    end = time.time() + timeout
    while time.time() < end:
        done = [p for p in Path(download_dir).iterdir()
                if p.suffix.lower() == '.xlsx' and p.stat().st_mtime >= started - 1]
        busy = [p for p in Path(download_dir).iterdir() if p.suffix in ('.crdownload', '.tmp')]
        if done and not busy:
            return max(done, key=lambda p: p.stat().st_mtime)
        time.sleep(1)
    return None


def download_customer_list(download_dir, headless=True, log=print):
    """Sign in, export the Customers list to Excel, return the .xlsx's Path.

    Raises ErpError with a readable reason. On a failure after sign-in a
    screenshot is saved next to where the file would have gone."""
    cfg = settings_from_env()
    download_dir = Path(download_dir).resolve()
    download_dir.mkdir(parents=True, exist_ok=True)
    # Chrome downloads into a throwaway folder and only the .xlsx is moved
    # out. Chrome writes things of its own into whatever download folder it
    # is given (its on-device AI model, 33 MB, arrived as "downloads.htm"),
    # and none of that belongs beside the customer lists.
    staging = Path(tempfile.mkdtemp(prefix='erp_dl_'))

    drv = _driver(staging, headless=headless)
    signed_in = False
    try:
        log('Signing in to the ERP...')
        _sign_in(drv, cfg)
        signed_in = True
        log('Signed in. Searching "customer list"...')
        _open_customers(drv, cfg)
        time.sleep(2)  # let the page settle; the tip pops up a moment after load
        tip = _find(drv, TIP_CLOSE, timeout=3)
        if tip is not None:
            _click(drv, tip)
            time.sleep(1)
        started = time.time()
        item = None
        for _attempt in range(3):
            share = _find(drv, SHARE, timeout=WAIT)
            if share is None:
                raise ErpError('The Share button disappeared from the Customers list.')
            _click(drv, share)
            item = _find(drv, OPEN_IN_EXCEL, timeout=6)
            if item is not None:
                break
        if item is None:
            raise ErpError('Clicked Share three times, but "Open in Excel" never appeared in its menu.')
        log('Share -> Open in Excel. Waiting for the file...')
        _click(drv, item)
        path = _wait_for_file(staging, started)
        if path is None:
            raise ErpError(f'No Excel file arrived within {DOWNLOAD_WAIT}s of Open in Excel.')
        return Path(shutil.move(str(path), str(download_dir / path.name)))
    except ErpError:
        if signed_in:
            _shot(drv, download_dir, log)
        raise
    except Exception as e:
        if signed_in:
            _shot(drv, download_dir, log)
        raise ErpError(f'{type(e).__name__}: {e}') from e
    finally:
        drv.quit()
        shutil.rmtree(staging, ignore_errors=True)


def _shot(drv, folder, log):
    try:
        drv.switch_to.default_content()
        p = Path(folder) / f'erp_error_{time.strftime("%Y%m%d_%H%M%S")}.png'
        drv.save_screenshot(str(p))
        log(f'Screenshot of the ERP page saved to {p}')
    except Exception:
        pass
