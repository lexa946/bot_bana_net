import re
from urllib.parse import urlsplit

from aiogram.types import Message


URL_PATTERN = re.compile(r"https?://[^\s<>]+", re.IGNORECASE)
VIDEO_HOSTS = {
    "youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com",
    "youtu.be", "www.youtu.be", "instagram.com", "www.instagram.com",
    "m.instagram.com",
}


def find_video_url(text: str | None) -> str | None:
    if not text:
        return None
    for match in URL_PATTERN.finditer(text):
        url = match.group(0).rstrip(".,!?;:)]}")
        try:
            parsed = urlsplit(url)
            host = parsed.hostname
        except ValueError:
            continue
        if host not in VIDEO_HOSTS:
            continue
        path = parsed.path.lower()
        if host.endswith("instagram.com"):
            video_path = re.fullmatch(r"/(reel|reels|p|tv)/([A-Za-z0-9_-]+)/?", parsed.path, re.IGNORECASE)
            if not video_path:
                continue
            kind, video_id = video_path.groups()
            return f"https://www.instagram.com/{kind.lower()}/{video_id}/"
        elif host.endswith("youtu.be"):
            if path == "/":
                continue
        elif not path.startswith(("/watch", "/shorts/", "/live/", "/embed/")):
            continue
        return url
    return None


def video_filter(message: Message) -> bool:
    return find_video_url(message.text or message.caption) is not None
