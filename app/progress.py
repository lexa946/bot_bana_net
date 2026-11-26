import asyncio
from contextlib import suppress

from aiogram.types import Message


FRAMES = ("⏳", "⌛", "🔄")


class DownloadProgress:
    def __init__(self, message: Message, interval: float = 2.0):
        self.message = message
        self.interval = interval
        self.stage = "Ищу видео"
        self.percent: int | None = 0
        self.frame = 0
        self._task: asyncio.Task | None = None
        self._loop = asyncio.get_running_loop()

    def render(self) -> str:
        percent = f"{self.percent}%" if self.percent is not None else "…%"
        filled = 0 if self.percent is None else min(10, self.percent // 10)
        bar = "🟩" * filled + "⬜" * (10 - filled)
        return f"{FRAMES[self.frame % len(FRAMES)]} {self.stage}\n{bar} {percent}"

    def update_from_thread(self, stage: str, percent: int | None) -> None:
        self._loop.call_soon_threadsafe(self._apply_update, stage, percent)

    def _apply_update(self, stage: str, percent: int | None) -> None:
        self.stage = stage
        self.percent = percent

    async def start(self) -> None:
        await self.message.edit_text(self.render())
        self._task = asyncio.create_task(self._animate())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def _animate(self) -> None:
        while True:
            await asyncio.sleep(self.interval)
            self.frame += 1
            try:
                await self.message.edit_text(self.render())
            except Exception:
                # A temporary Telegram edit error must not stop the download.
                pass
