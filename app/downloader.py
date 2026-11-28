from pathlib import Path
from dataclasses import dataclass
from subprocess import run
from time import monotonic
from typing import Callable
from urllib.parse import urlsplit

import yt_dlp

from app.config import settings
from app.quality import choices_for


MAX_VIDEO_SIZE = 50_000_000


class DownloadTooLarge(Exception):
    pass


class InstagramAccessRestricted(Exception):
    pass


@dataclass(frozen=True)
class DownloadResult:
    path: Path
    quality_reduced: bool = False


def _prepare_mp4(source: Path, target: Path, video_bitrate: int | None = None) -> None:
    rate_options = []
    if video_bitrate is not None:
        rate_options = ["-maxrate", str(video_bitrate), "-bufsize", str(video_bitrate)]
    run(
        [
            "ffmpeg", "-y", "-nostdin", "-hide_banner", "-loglevel", "error",
            "-i", str(source), "-map", "0:v:0", "-map", "0:a:0?",
            "-vf", "scale='min(iw,1920)':'min(ih,1920)':force_original_aspect_ratio=decrease:force_divisible_by=2",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "fast", "-crf", "22",
            *rate_options,
            "-fpsmax", "30", "-fps_mode", "cfr", "-c:a", "aac", "-b:a", "96k", "-ac", "2",
            "-movflags", "+faststart", str(target),
        ],
        check=True,
        timeout=300,
    )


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
                    target = directory / "video.telegram.mp4"
                    _prepare_mp4(path, target)
                    compressed = target.stat().st_size > MAX_VIDEO_SIZE
                    if compressed:
                        duration = float(run(
                            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
                             "-of", "default=noprint_wrappers=1:nokey=1", str(target)],
                            check=True, capture_output=True, text=True, timeout=30,
                        ).stdout)
                        video_bitrate = int(MAX_VIDEO_SIZE * 8 * 0.95 / (duration + 1)) - 96_000
                        if video_bitrate > 0:
                            _prepare_mp4(path, target, video_bitrate)
                    if target.stat().st_size <= MAX_VIDEO_SIZE:
                        return DownloadResult(target, compressed or choice.rank < best_rank)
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
        "merge_output_format": "mkv",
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
    if is_instagram and settings.INSTAGRAM_COOKIES_FILE:
        options["cookiefile"] = settings.INSTAGRAM_COOKIES_FILE
    try:
        return _download_selected(url, directory, options, on_progress)
    except yt_dlp.utils.DownloadError as public_error:
        if is_instagram and "isn't available to everyone" in str(public_error).lower():
            raise InstagramAccessRestricted() from public_error
        raise
