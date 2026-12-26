"""Real-browser (Chromium) transport for the ePOS portal.

Why this exists: on a user's PC the bare URL
``https://epos.jk.gov.in/SRC_Trans_Int`` opens fine in a real browser,
but every scripted HTTP variant returned HTTP 404 -- even with
homepage session cookies, a full Chrome header set and curl-cffi
TLS/HTTP2 impersonation (site-health confirmed all of these on a real
PC). NIC's front server is evidently distinguishing real browsers by
more than transport fingerprint. The reliable fix is to *be* a real
browser: drive an actual Chromium window with Playwright, exactly
like the screenshot that works, then parse the resulting page with
the same parser the HTTP client uses.

Interface-compatible with ``EposClient`` (``open_form`` /
``fetch_captcha`` / ``submit`` / ``close``), so the web UI, CLI and
batch jobs can use either transport transparently.

Threading: Playwright's async API objects are bound to the event loop
that created them, while Flask may call us from several request
threads. All browser work therefore runs on one dedicated background
thread with its own event loop; public methods are safe to call from
any thread and block until the browser finishes.

Automation masking: launches with ``--disable-blink-features=
AutomationControlled`` and removes ``navigator.webdriver`` so the page
sees an ordinary Chromium. Headed mode is preferred when a display is
available (``EPOS_BROWSER_HEADLESS=0/1`` overrides).
"""

from __future__ import annotations

import asyncio
import glob
import os
import threading

from .client import (
    USER_AGENT,
    CaptchaChallenge,
    EposError,
    candidate_urls,
    discover_form,
)
from .parser import parse_result_html

INSTALL_HINT = (
    "Real-browser mode needs Playwright's Chromium. Run ./run.sh on Linux "
    "(it installs Python packages AND downloads Chromium, one-time) or: "
    "pip install -r requirements.txt && python -m playwright install chromium"
)

_LAUNCH_ARGS = [
    "--disable-blink-features=AutomationControlled",
    "--no-sandbox",
    "--disable-dev-shm-usage",
    "--disable-gpu",
]

# Where a system Chrome/Chromium may already live (user's working
# browser binary can be driven directly, no download needed).
_SYSTEM_BROWSERS = [
    "/usr/bin/google-chrome",
    "/usr/bin/google-chrome-stable",
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
    "/usr/bin/microsoft-edge",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
]

_USER_AGENT = USER_AGENT


def _playwright_browsers_dir() -> str:
    env = os.environ.get("PLAYWRIGHT_BROWSERS_PATH")
    if env:
        return os.path.expanduser(env)
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~\\AppData\\Local")
        return os.path.join(base, "ms-playwright")
    if _is_darwin():
        return os.path.expanduser("~/Library/Caches/ms-playwright")
    return os.path.expanduser("~/.cache/ms-playwright")


def _is_darwin() -> bool:
    return os.uname().sysname == "Darwin" if hasattr(os, "uname") else False


def find_chromium_executable() -> str | None:
    """Existing Chrome/Chromium binary: env override, then a system
    browser, then Playwright's downloaded builds. None if absent."""
    override = os.environ.get("EPOS_BROWSER_EXECUTABLE", "").strip()
    if override and os.path.exists(override):
        return override
    for path in _SYSTEM_BROWSERS:
        if os.path.exists(path):
            return path
    root = _playwright_browsers_dir()
    patterns = [
        "chromium-*/chrome-linux/chrome",
        "chromium_headless_shell-*/chrome-linux/headless_shell",
        "chromium-*/chrome-win/chrome.exe",
        "chromium_headless_shell-*/chrome-win/headless_shell.exe",
        "chromium-*/chrome-mac/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
        "chromium_headless_shell-*/chrome-mac/headless_shell",
    ]
    for pattern in patterns:
        hits = sorted(glob.glob(os.path.join(root, pattern)), reverse=True)
        if hits:
            return hits[0]
    return None


def playwright_package_available() -> bool:
    try:
        import playwright.async_api  # noqa: F401

        return True
    except Exception:
        return False


def browser_available() -> bool:
    """Playwright package importable AND a Chromium binary present."""
    return playwright_package_available() and find_chromium_executable() is not None


def want_headless() -> bool:
    """Headed when a display exists (looks most like the user's real
    browser), headless otherwise. EPOS_BROWSER_HEADLESS=0/1 overrides."""
    env = os.environ.get("EPOS_BROWSER_HEADLESS", "").strip().lower()
    if env in ("0", "false", "no", "off"):
        return False
    if env in ("1", "true", "yes", "on"):
        return True
    if os.name == "nt":
        return False  # Windows desktop session assumed; harmless if not
    return not bool(os.environ.get("DISPLAY"))


def name_selector(field_name: str) -> str:
    """CSS selector for an input by its exact name attribute."""
    escaped = field_name.replace("\\", "\\\\").replace('"', '\\"')
    return f'[name="{escaped}"]'


class BrowserEposClient:
    """Drives a real Chromium through the same form the HTTP client uses."""

    def __init__(self, base_url: str | None = None, timeout: float = 30.0,
                 headless: bool | None = None):
        from .client import DEFAULT_URL

        self.base_url = base_url or os.environ.get("EPOS_URL", DEFAULT_URL)
        self.timeout = float(timeout)
        self.headless = want_headless() if headless is None else bool(headless)
        self.form = None
        self.form_url: str | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._pw = None
        self._browser = None
        self._context = None
        self._page = None
        self._started = False

    # -- dedicated loop thread -------------------------------------------
    def _ensure_loop(self) -> asyncio.AbstractEventLoop:
        if self._loop is None:
            self._loop = asyncio.new_event_loop()
            self._thread = threading.Thread(
                target=self._loop.run_forever, name="epos-browser", daemon=True
            )
            self._thread.start()
        return self._loop

    def _call(self, coro, timeout_s: float | None = None):
        loop = self._ensure_loop()
        if not self._started:
            fut = asyncio.run_coroutine_threadsafe(self._start(), loop)
            try:
                fut.result(timeout=(timeout_s or self.timeout) + 30)
            except Exception as exc:  # noqa: BLE001
                raise self._wrap_error(exc, starting=True) from exc
            self._started = True
        fut = asyncio.run_coroutine_threadsafe(coro, loop)
        try:
            return fut.result(timeout=(timeout_s or self.timeout) + 30)
        except Exception as exc:  # noqa: BLE001
            if isinstance(exc, EposError):
                raise
            raise self._wrap_error(exc) from exc

    @staticmethod
    def _wrap_error(exc: Exception, starting: bool = False) -> EposError:
        text = f"{exc.__class__.__name__}: {exc}"
        if starting and ("Executable doesn't exist" in text or "playwright" in text.lower()
                         or "ModuleNotFound" in exc.__class__.__name__
                         or "No module named 'playwright'" in text):
            return EposError(f"Could not start the real browser. {INSTALL_HINT}. ({text[:200]})")
        if "Timeout" in exc.__class__.__name__ or "timeout" in text.lower():
            return EposError(
                "The real browser timed out waiting for the NIC portal — it is often "
                "slow/busy. Wait a few minutes and try again. "
                f"({exc.__class__.__name__})"
            )
        return EposError(f"Real-browser check failed ({text[:300]}). {INSTALL_HINT}")

    async def _start(self):
        from playwright.async_api import async_playwright

        self._pw = await async_playwright().start()
        exe = os.environ.get("EPOS_BROWSER_EXECUTABLE", "").strip() \
            or find_chromium_executable()
        kwargs: dict = {"headless": self.headless, "args": _LAUNCH_ARGS}
        if exe:
            kwargs["executable_path"] = exe
        try:
            self._browser = await self._pw.chromium.launch(**kwargs)
        except Exception:
            if self.headless:
                raise
            # Headed launch can fail without a usable display; retry headless.
            kwargs["headless"] = True
            self.headless = True
            self._browser = await self._pw.chromium.launch(**kwargs)
        self._context = await self._browser.new_context(
            user_agent=_USER_AGENT,
            locale="en-IN",
            viewport={"width": 1366, "height": 850},
            ignore_https_errors=True,
        )
        await self._context.add_init_script(
            "Object.defineProperty(navigator, 'webdriver', "
            "{get: () => undefined, configurable: true});"
        )
        self._page = await self._context.new_page()
        self._page.set_default_timeout(int(self.timeout * 1000))

        async def _accept_dialog(dialog):
            try:
                await dialog.accept()
            except Exception:
                pass

        self._page.on("dialog", _accept_dialog)

    async def _shutdown(self):
        for closable in (self._context, self._browser):
            try:
                if closable is not None:
                    await closable.close()
            except Exception:
                pass
        try:
            if self._pw is not None:
                await self._pw.stop()
        except Exception:
            pass
        self._context = self._browser = self._pw = self._page = None

    def close(self) -> None:
        if self._loop is None:
            return
        try:
            if self._started:
                fut = asyncio.run_coroutine_threadsafe(
                    self._shutdown(), self._loop)
                fut.result(timeout=15)
        except Exception:
            pass
        try:
            self._loop.call_soon_threadsafe(self._loop.stop)
            if self._thread is not None:
                self._thread.join(timeout=5)
        except Exception:
            pass
        self._loop = None
        self._thread = None
        self._started = False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False

    # -- form flow (mirror EposClient) ------------------------------------
    def open_form(self):
        self.form = self._call(self._open_form())
        return self.form

    async def _open_form(self):
        timeout_ms = int(self.timeout * 1000)
        last_status = None
        last_url = ""
        for candidate in candidate_urls(self.base_url):
            resp = None
            try:
                resp = await self._page.goto(
                    candidate, wait_until="domcontentloaded", timeout=timeout_ms)
            except Exception:
                # Navigation timeout / error page: record and try next variant.
                last_status = getattr(resp, "status", None)
                continue
            last_url = self._page.url or candidate
            last_status = resp.status if resp is not None else None
            if last_status is not None and last_status >= 400:
                continue
            try:
                await self._page.wait_for_timeout(400)
            except Exception:
                pass
            html = await self._page.content()
            try:
                form = discover_form(html, last_url)
            except EposError:
                continue
            if not (form.rc_field or form.captcha_field):
                continue
            self.form = form
            self.form_url = last_url
            return form
        raise EposError(
            f"The real Chromium browser also could not open the Beneficiary "
            f"Details form (last URL {last_url or self.base_url}, HTTP "
            f"{last_status}). Test {self.base_url} in your own browser — if it "
            f"opens there, send the site-health Copy-report text. {INSTALL_HINT}"
        )

    async def _captcha_locator(self):
        page = self._page
        selectors = [
            'img[src*="captcha" i]',
            'img[id*="captcha" i]',
            'img[alt*="captcha" i]',
        ]
        if self.form is not None and self.form.captcha_img_url:
            key = self.form.captcha_img_url.split("?")[0].rstrip("/").split("/")[-1]
            if key:
                selectors.insert(0, f'img[src*="{key}"]')
        for sel in selectors:
            loc = page.locator(sel)
            try:
                if await loc.count() > 0:
                    return loc.first
            except Exception:
                continue
        # Fallback: tag the <img> nearest the captcha input, then screenshot it.
        field = self.form.captcha_field if self.form else ""
        await page.evaluate(
            """([field]) => {
                const imgs = [...document.querySelectorAll('img')];
                let hit = imgs.find(i => /captcha/i.test(
                    (i.getAttribute('src') || '') + ' ' + i.id + ' ' + i.alt));
                if (!hit && field) {
                    let el = document.querySelector('[name="' + field + '"]');
                    for (let d = 0; d < 6 && el && !hit; d++) {
                        el = el.parentElement;
                        if (el) hit = el.querySelector('img');
                    }
                }
                document.querySelectorAll('[data-epos-captcha]').forEach(e =>
                    e.removeAttribute('data-epos-captcha'));
                if (hit) hit.setAttribute('data-epos-captcha', '1');
                return !!hit;
            }""",
            [field],
        )
        loc = page.locator('[data-epos-captcha="1"]')
        if await loc.count() > 0:
            return loc.first
        return None

    def fetch_captcha(self) -> CaptchaChallenge:
        return self._call(self._fetch_captcha())

    async def _fetch_captcha(self):
        if self.form is None:
            await self._open_form()
        loc = await self._captcha_locator()
        if loc is None:
            raise EposError(
                "No captcha image found on the portal form in the browser. "
                "The portal layout may have changed — open SRC_Trans_Int in "
                "your browser and send a screenshot."
            )
        await loc.scroll_into_view_if_needed()
        image = await loc.screenshot()
        return CaptchaChallenge(image_bytes=image, content_type="image/png")

    def submit(self, rc_number: str, captcha_text: str):
        return self._call(self._submit(rc_number, captcha_text))

    async def _submit(self, rc_number: str, captcha_text: str):
        if self.form is None:
            await self._open_form()
        page = self._page
        form = self.form
        if form.rc_field:
            await page.locator(name_selector(form.rc_field)).first.fill(rc_number)
        if form.captcha_field:
            await page.locator(name_selector(form.captcha_field)).first.fill(captcha_text)
        # Month/Year selects keep the page's pre-selected values (the
        # current month, as in a normal browser visit).
        submit_loc = None
        if form.submit_field:
            submit_loc = page.locator(name_selector(form.submit_field)).first
        else:
            submit_loc = page.locator(
                'input[type="submit"], button[type="submit"]').first
        try:
            async with page.expect_navigation(
                    wait_until="domcontentloaded", timeout=int(self.timeout * 1000)):
                await submit_loc.click()
        except Exception:
            # Postback may not navigate (same-page update); give it a moment.
            try:
                await page.wait_for_load_state("domcontentloaded",
                                               timeout=int(self.timeout * 1000))
            except Exception:
                pass
            await page.wait_for_timeout(1000)
        html = await page.content()
        parsed = parse_result_html(html, rc_number_hint=rc_number)
        if parsed.captcha_error:
            try:
                self.form = discover_form(html, self.form_url or self.base_url)
                self.form_url = page.url or self.form_url
            except EposError:
                pass
            return "captcha_failed", parsed
        if not parsed.found:
            return "not_found", parsed
        return "ok", parsed
