#!/usr/bin/env python3
"""Refresh Instagram cookies from an existing Netscape cookie file."""

import argparse
import os
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import unquote, urlsplit


DEFAULT_PROFILE = Path("/data/instagram_profile")


def proxy_options(url):
    parsed = urlsplit(url)
    if parsed.scheme not in {"http", "https", "socks5"} or not parsed.hostname or not parsed.port:
        raise ValueError("Укажите proxy_url в формате http://host:port или socks5://host:port.")
    host = parsed.hostname
    if ":" in host:
        host = f"[{host}]"
    options = {"server": f"{parsed.scheme}://{host}:{parsed.port}"}
    if parsed.username is not None and parsed.scheme == "socks5":
        raise ValueError("Chromium не поддерживает авторизацию на SOCKS5. Используйте HTTP-прокси.")
    if parsed.username is not None:
        options["username"] = unquote(parsed.username)
        options["password"] = unquote(parsed.password or "")
    return options


def instagram_cookies(context):
    return [
        cookie for cookie in context.cookies()
        if cookie["domain"].lstrip(".").lower() == "instagram.com"
        or cookie["domain"].lower().endswith(".instagram.com")
    ]


def write_cookies(path, cookies):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(
        mode="w", encoding="utf-8", newline="\n", dir=path.parent, delete=False
    ) as stream:
        temp = Path(stream.name)
        try:
            stream.write("# Netscape HTTP Cookie File\n")
            for cookie in cookies:
                domain = cookie["domain"]
                fields = (
                    "#HttpOnly_" + domain if cookie["httpOnly"] else domain,
                    "TRUE" if domain.startswith(".") else "FALSE",
                    cookie["path"],
                    "TRUE" if cookie["secure"] else "FALSE",
                    str(max(0, int(cookie["expires"]))),
                    cookie["name"],
                    cookie["value"],
                )
                if any(any(char in field for char in "\t\r\n") for field in fields):
                    raise ValueError("Cookie нельзя записать в формате Netscape.")
                stream.write("\t".join(fields) + "\n")
            stream.close()
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)


def load_netscape_cookies(path):
    cookies = []
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        if not raw_line or raw_line.startswith("#") and not raw_line.startswith("#HttpOnly_"):
            continue
        fields = raw_line.split("\t")
        if len(fields) != 7:
            continue
        domain, include_subdomains, cookie_path, secure, expires, name, value = fields
        http_only = domain.startswith("#HttpOnly_")
        if http_only:
            domain = domain[len("#HttpOnly_"):]
        cookies.append({
            "name": name,
            "value": value,
            "domain": domain,
            "path": cookie_path,
            "expires": float(expires) if int(expires) > 0 else -1,
            "httpOnly": http_only,
            "secure": secure.upper() == "TRUE",
            "sameSite": "None" if secure.upper() == "TRUE" else "Lax",
        })
    if not cookies:
        raise ValueError("В файле cookies не найдено записей Netscape.")
    return cookies


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=Path("/data/instagram_cookies.txt"), help="Исходный Netscape cookie-файл")
    parser.add_argument(
        "--profile", type=Path, default=DEFAULT_PROFILE,
        help="Постоянная папка профиля Chromium",
    )
    parser.add_argument("--output", type=Path, default=Path("/data/instagram_cookies.pending.txt"), help="Куда сохранить обновлённые cookies")
    parser.add_argument("--proxy-url", default=os.environ.get("PROXY_URL"), help="Необязательный URL прокси")
    args = parser.parse_args()
    os.umask(0o077)
    try:
        from playwright.sync_api import Error as PlaywrightError, sync_playwright
    except ImportError:
        print("Установите Playwright командой python -m pip install playwright.", file=sys.stderr)
        return 1

    try:
        cookies_to_import = load_netscape_cookies(args.input)
        proxy = proxy_options(args.proxy_url.strip()) if args.proxy_url and args.proxy_url.strip() else None
        args.profile.mkdir(parents=True, exist_ok=True)
        with sync_playwright() as playwright:
            context = playwright.chromium.launch_persistent_context(
                str(args.profile), headless=True, proxy=proxy,
            )
            try:
                page = context.pages[0] if context.pages else context.new_page()
                context.clear_cookies()
                context.add_cookies(cookies_to_import)
                response = page.goto("https://www.instagram.com/", wait_until="commit", timeout=45_000)
                if response and response.status >= 400:
                    raise RuntimeError(f"Instagram вернул HTTP {response.status}.")
                page.wait_for_timeout(5_000)
                cookies = instagram_cookies(context)
                if not any(cookie["name"] == "sessionid" and cookie["value"] for cookie in cookies):
                    raise RuntimeError("Instagram не принял cookies: sessionid отсутствует после открытия сайта.")
                if "/accounts/login" in page.url or "/challenge" in page.url:
                    raise RuntimeError("Instagram перенаправил на вход или проверку. Обновлённый файл не сохранён.")
            finally:
                context.close()
        write_cookies(args.output, cookies)
    except (ValueError, RuntimeError) as exc:
        print(exc, file=sys.stderr)
        return 1
    except (OSError, PlaywrightError) as exc:
        print(f"Сбой экспорта ({type(exc).__name__}). Проверьте установку Chromium, доступ к файлам и прокси.", file=sys.stderr)
        return 1
    print("Файл cookies для проверки сохранён.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
