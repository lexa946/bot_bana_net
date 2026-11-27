from pathlib import Path
from dataclasses import dataclass
from threading import Lock
from time import monotonic
from typing import Callable

from instagrapi import Client
import requests

from app.config import settings


class InstagramLoginError(Exception):
    pass


class InstagramTooLarge(Exception):
    pass


@dataclass(frozen=True)
class InstagramResult:
    path: Path
    quality_reduced: bool


def _download_variant(client: Client, media_pk: int, directory: Path, on_progress) -> InstagramResult:
    from app.downloader import MAX_VIDEO_SIZE

    media = client.media_info_v1(media_pk)
    variants = []
    try:
        resources = client.video_refresh_resources(media.id)
        variants = resources.get("video_versions") or []
    except Exception:
        pass
    if media.video_url:
        variants.append({
            "url": str(media.video_url),
            "height": getattr(media.dimensions, "height", None),
            "width": getattr(media.dimensions, "width", None),
        })
    variants = [item for item in variants if item.get("url") and (item.get("height") or 0) >= 360]
    if not variants:
        raise InstagramTooLarge()
    variants.sort(key=lambda item: (item.get("height") or 0, item.get("width") or 0, item.get("bitrate") or 0), reverse=True)
    proxies = {"http": settings.PROXY_URL, "https": settings.PROXY_URL} if settings.PROXY_URL else None
    target = directory / "video.mp4"
    for index, variant in enumerate(variants):
        try:
            head = requests.head(variant["url"], proxies=proxies, timeout=20, allow_redirects=True)
            known_size = int(head.headers.get("Content-Length", 0)) if head.ok else 0
        except requests.RequestException:
            known_size = 0
        if known_size > MAX_VIDEO_SIZE:
            continue
        if on_progress:
            on_progress(f"Выбрано качество {variant['height']}p", None)
        try:
            with requests.get(variant["url"], proxies=proxies, timeout=30, stream=True) as response:
                response.raise_for_status()
                size = int(response.headers.get("Content-Length", 0))
                if size > MAX_VIDEO_SIZE:
                    continue
                received = 0
                with target.open("wb") as output:
                    for chunk in response.iter_content(chunk_size=256 * 1024):
                        received += len(chunk)
                        if received > MAX_VIDEO_SIZE:
                            break
                        output.write(chunk)
                        if on_progress and size:
                            on_progress("Загружаю видео Instagram", min(100, received * 100 // size))
                if received <= MAX_VIDEO_SIZE:
                    return InstagramResult(target, index > 0)
        except requests.RequestException:
            target.unlink(missing_ok=True)
            raise
        target.unlink(missing_ok=True)
    raise InstagramTooLarge()


_client: Client | None = None
_client_lock = Lock()
_retry_after = 0.0


def download_authenticated(
    url: str,
    directory: Path,
    on_progress: Callable[[str, int | None], None] | None = None,
) -> InstagramResult:
    global _client, _retry_after

    with _client_lock:
        if _client is None:
            if monotonic() < _retry_after:
                raise InstagramLoginError("Instagram login is cooling down")
            if on_progress:
                on_progress("Вхожу в Instagram", None)
            client = Client()
            client.set_proxy(settings.PROXY_URL)
            session_path = Path(settings.INSTAGRAM_SESSION_FILE)
            session_path.parent.mkdir(parents=True, exist_ok=True)
            try:
                if session_path.is_file():
                    client.load_settings(session_path)
                client.login(
                    settings.INSTAGRAM_USERNAME,
                    settings.INSTAGRAM_PASSWORD,
                    verification_code=settings.INSTAGRAM_VERIFICATION_CODE or "",
                )
            except Exception as exc:
                _retry_after = monotonic() + 600
                raise InstagramLoginError() from exc
            client.dump_settings(session_path)
            _client = client
            _retry_after = 0.0

        if on_progress:
            on_progress("Загружаю видео Instagram", None)
        try:
            media_pk = _client.media_pk_from_url(url)
            return _download_variant(_client, media_pk, directory, on_progress)
        except InstagramTooLarge:
            raise
        except Exception:
            _client = None
            raise
