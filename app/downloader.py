from pathlib import Path
from dataclasses import dataclass
import logging
from time import monotonic
from typing import Callable
from urllib.parse import urlsplit

import yt_dlp

from app.config import settings
from app.instagram import InstagramLoginError, InstagramTooLarge, download_authenticated
from app.instagram_browser import generate_cookies
from app.quality import choices_for


MAX_VIDEO_SIZE = 50_000_000
logger = logging.getLogger(__name__)


class DownloadTooLarge(Exception):
    pass


@dataclass(frozen=True)
class DownloadResult:
    path: Path
    quality_reduced: bool = False


def _download_selected(url: str, directory: Path, options: dict, on_progress) -> DownloadResult:
    with yt_dlp.YoutubeDL(options) as downloader:
        info = downloader.extract_info(url, download=False)
    if not info:
        raise RuntimeError("Video metadata is unavailable")
    choices, best_rank = choices_for(info, MAX_VIDEO_SIZE)
    if not choices:
        raise DownloadTooLarge()

    for choice in choices:
        if on_progress:
            on_progress(f"Выбрано качество {choice.height}p", None)
        attempt_options = {**options, "format": choice.selector}
        try:
            with yt_dlp.YoutubeDL(attempt_options) as downloader:
                downloader.download([url])
            files = [path for path in directory.glob("video.*") if path.is_file() and not path.name.endswith((".part", ".ytdl"))]
            if files:
                path = max(files, key=lambda item: item.stat().st_size)
                if path.stat().st_size <= MAX_VIDEO_SIZE:
                    return DownloadResult(path, choice.rank < best_rank)
        except DownloadTooLarge:
            pass
        except yt_dlp.utils.DownloadError as exc:
            # yt-dlp may reject a stream after learning its size from HTTP headers.
            if "file is larger than max-filesize" not in str(exc).lower() and "larger than max-filesize" not in str(exc).lower():
                raise
        for path in directory.glob("video.*"):
            if path.is_file():
                path.unlink()
    raise DownloadTooLarge()


def download_video(
    url: str,
    directory: Path,
    on_progress: Callable[[str, int | None], None] | None = None,
) -> DownloadResult:
    is_instagram = urlsplit(url).hostname in {"instagram.com", "www.instagram.com", "m.instagram.com"}
    if is_instagram and bool(settings.INSTAGRAM_USERNAME) != bool(settings.INSTAGRAM_PASSWORD):
        raise InstagramLoginError("Both Instagram credentials are required")
    auto_cookie_path = None
    if is_instagram and not settings.INSTAGRAM_COOKIES_FILE and settings.INSTAGRAM_USERNAME:
        auto_cookie_path = Path(settings.INSTAGRAM_AUTO_COOKIES_FILE)
    generated_cookies = False

    if auto_cookie_path and not auto_cookie_path.is_file():
        try:
            instagram_result = download_authenticated(url, directory, on_progress)
        except InstagramTooLarge as exc:
            raise DownloadTooLarge() from exc
        except InstagramLoginError as exc:
            cause_name = type(exc.__cause__).__name__ if exc.__cause__ else "Unknown"
            logger.warning("Instagram rejected password login: %s", cause_name)
            try:
                if on_progress:
                    on_progress("Вхожу через браузер", None)
                generate_cookies(auto_cookie_path)
                generated_cookies = True
            except Exception as browser_exc:
                logger.warning("Instagram browser login failed: %s", type(browser_exc).__name__)
        else:
            if instagram_result.path.stat().st_size > MAX_VIDEO_SIZE:
                raise DownloadTooLarge()
            return DownloadResult(instagram_result.path, instagram_result.quality_reduced)

    last_report = 0.0
    last_stage = ""

    def check_size(progress: dict) -> None:
        nonlocal last_report, last_stage
        if progress.get("downloaded_bytes", 0) > MAX_VIDEO_SIZE:
            raise DownloadTooLarge()

        if on_progress is None:
            return
        status = progress.get("status")
        if status == "finished":
            on_progress("Подготавливаю файл", None)
            return
        if status != "downloading":
            return

        info = progress.get("info_dict") or {}
        stage = "Загружаю аудио" if info.get("vcodec") == "none" else "Загружаю видео"
        now = monotonic()
        if stage == last_stage and now - last_report < 0.5:
            return
        total = progress.get("total_bytes") or progress.get("total_bytes_estimate")
        percent = min(100, int(progress.get("downloaded_bytes", 0) * 100 / total)) if total else None
        on_progress(stage, percent)
        last_stage, last_report = stage, now

    options = {
        "proxy": settings.PROXY_URL,
        "outtmpl": str(directory / "video.%(ext)s"),
        "merge_output_format": "mp4",
        "noplaylist": True,
        "playlist_items": "1",
        "max_filesize": MAX_VIDEO_SIZE,
        "progress_hooks": [check_size],
        "socket_timeout": 30,
        "retries": 3,
        "fragment_retries": 3,
        "concurrent_fragment_downloads": 4,
        "quiet": True,
        "no_warnings": True,
    }
    if is_instagram:
        if settings.INSTAGRAM_COOKIES_FILE:
            options["cookiefile"] = settings.INSTAGRAM_COOKIES_FILE
        elif auto_cookie_path and auto_cookie_path.is_file():
            options["cookiefile"] = str(auto_cookie_path)

    try:
        return _download_selected(url, directory, options, on_progress)
    except yt_dlp.utils.DownloadError as exc:
        auth_error = "login" in str(exc).lower() or "rate-limit" in str(exc).lower()
        if not auth_error or not auto_cookie_path or generated_cookies or not auto_cookie_path.is_file():
            raise
        if on_progress:
            on_progress("Обновляю вход Instagram", None)
        generate_cookies(auto_cookie_path)
        return _download_selected(url, directory, options, on_progress)
