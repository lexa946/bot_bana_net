from dataclasses import dataclass


MIN_HEIGHT = 360


@dataclass(frozen=True)
class FormatChoice:
    selector: str
    height: int
    size: int | None
    approximate: bool
    rank: tuple


def _size(fmt: dict, duration: float | None) -> tuple[int | None, bool]:
    if fmt.get("filesize"):
        return int(fmt["filesize"]), False
    if fmt.get("filesize_approx"):
        return int(fmt["filesize_approx"]), True
    bitrate = fmt.get("tbr") or fmt.get("vbr") or fmt.get("abr")
    if bitrate and duration:
        return int(float(bitrate) * float(duration) * 125), True
    return None, True


def choices_for(info: dict, max_size: int) -> tuple[list[FormatChoice], tuple | None]:
    formats = info.get("formats") or []
    duration = info.get("duration")
    videos = [
        fmt for fmt in formats
        if fmt.get("vcodec") not in (None, "none")
        and (fmt.get("height") or 0) >= MIN_HEIGHT
        and fmt.get("protocol") in {"https", "http"}
    ]
    audios = [
        fmt for fmt in formats
        if fmt.get("format_id")
        and fmt.get("vcodec") == "none"
        and fmt.get("acodec") not in (None, "none")
        and fmt.get("protocol") in {"https", "http"}
    ]
    choices = []

    for video in videos:
        if not video.get("format_id"):
            continue
        has_audio = video.get("acodec") not in (None, "none")
        streams = [None] if has_audio or not audios else audios
        for audio in streams:
            video_size, video_approx = _size(video, duration)
            audio_size, audio_approx = _size(audio, duration) if audio else (0, False)
            size = video_size + audio_size if video_size is not None and audio_size is not None else None
            approximate = video_approx or audio_approx
            rank = (
                int(video["height"]),
                float(video.get("fps") or 0),
                float(video.get("tbr") or video.get("vbr") or 0),
                float(audio.get("abr") or 0) if audio else float(video.get("abr") or 0),
                size or 0,
            )
            choices.append(FormatChoice(
                selector=f"{video['format_id']}+{audio['format_id']}" if audio else str(video["format_id"]),
                height=int(video["height"]), size=size, approximate=approximate, rank=rank,
            ))

    if not choices:
        return [], None
    best_rank = max(choice.rank for choice in choices)
    fitting = [choice for choice in choices if choice.size is None or choice.size <= max_size or choice.approximate]
    fitting.sort(key=lambda choice: (choice.rank, choice.size is not None), reverse=True)
    return fitting, best_rank
