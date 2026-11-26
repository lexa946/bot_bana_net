import os
import time
from http.cookiejar import Cookie, MozillaCookieJar
from pathlib import Path
from threading import Lock
from urllib.parse import unquote, urlsplit

from playwright.sync_api import sync_playwright
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from app.config import settings


class BrowserLoginError(Exception):
    pass


_login_lock = Lock()
_retry_after = 0.0


def _proxy_options(url: str) -> dict[str, str]:
    parsed = urlsplit(url)
    if not parsed.hostname or not parsed.port:
        raise BrowserLoginError("Invalid proxy URL")
    scheme = "socks5" if parsed.scheme == "socks5h" else parsed.scheme
    options = {"server": f"{scheme}://{parsed.hostname}:{parsed.port}"}
    if parsed.username:
        options["username"] = unquote(parsed.username)
    if parsed.password:
        options["password"] = unquote(parsed.password)
    return options


def _save_cookies(cookies: list[dict], path: Path) -> None:
    jar = MozillaCookieJar(str(path.with_suffix(".tmp")))
    for item in cookies:
        domain = item["domain"]
        if not domain.endswith("instagram.com"):
            continue
        expires = item.get("expires", -1)
        jar.set_cookie(Cookie(
            version=0, name=item["name"], value=item["value"],
            port=None, port_specified=False,
            domain=domain, domain_specified=True,
            domain_initial_dot=domain.startswith("."),
            path=item.get("path", "/"), path_specified=True,
            secure=item.get("secure", True),
            expires=int(expires) if expires and expires > 0 else None,
            discard=not (expires and expires > 0),
            comment=None, comment_url=None, rest={"HttpOnly": item.get("httpOnly", False)},
        ))
    if "sessionid" not in {cookie.name for cookie in jar}:
        raise BrowserLoginError("Instagram did not issue a session cookie")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(jar.filename)
    try:
        jar.save(ignore_discard=True, ignore_expires=True)
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def generate_cookies(path: Path) -> None:
    global _retry_after
    with _login_lock:
        if time.monotonic() < _retry_after:
            raise BrowserLoginError("Instagram login is cooling down")
        try:
            _generate_cookies(path)
        except Exception:
            _retry_after = time.monotonic() + 600
            raise
        _retry_after = 0.0


def _generate_cookies(path: Path) -> None:
    if not settings.INSTAGRAM_USERNAME or not settings.INSTAGRAM_PASSWORD:
        raise BrowserLoginError("Instagram credentials are missing")

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, proxy=_proxy_options(settings.PROXY_URL))
        try:
            context = browser.new_context(locale="en-US")
            page = context.new_page()
            try:
                response = page.goto("https://www.instagram.com/accounts/login/", wait_until="domcontentloaded", timeout=45000)
            except PlaywrightTimeoutError as exc:
                raise BrowserLoginError("login page did not load") from exc
            if response and response.status == 429:
                raise BrowserLoginError("Instagram login returned HTTP 429")
            try:
                page.locator('input[name="username"]').fill(settings.INSTAGRAM_USERNAME, timeout=20000)
                page.locator('input[name="password"]').fill(settings.INSTAGRAM_PASSWORD, timeout=20000)
                page.locator('button[type="submit"]').click(timeout=20000)
            except PlaywrightTimeoutError as exc:
                raise BrowserLoginError("login form was not available") from exc

            deadline = time.monotonic() + 60
            code_submitted = False
            while time.monotonic() < deadline:
                cookies = context.cookies("https://www.instagram.com/")
                if any(item["name"] == "sessionid" for item in cookies):
                    _save_cookies(cookies, path)
                    return
                if settings.INSTAGRAM_VERIFICATION_CODE and not code_submitted:
                    code_field = page.locator('input[name="verificationCode"], input[name="security_code"]')
                    if code_field.count():
                        code_field.first.fill(settings.INSTAGRAM_VERIFICATION_CODE)
                        page.locator('button[type="submit"]').click()
                        code_submitted = True
                time.sleep(2)
            raise BrowserLoginError("Instagram requires additional verification or rejected browser login")
        finally:
            browser.close()
