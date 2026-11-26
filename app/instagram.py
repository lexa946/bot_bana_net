from pathlib import Path
from threading import Lock
from time import monotonic
from typing import Callable

from instagrapi import Client

from app.config import settings


class InstagramLoginError(Exception):
    pass


_client: Client | None = None
_client_lock = Lock()
_retry_after = 0.0


def download_authenticated(
    url: str,
    directory: Path,
    on_progress: Callable[[str, int | None], None] | None = None,
) -> Path:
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
            return Path(_client.video_download(media_pk, folder=directory))
        except Exception:
            _client = None
            raise
