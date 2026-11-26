import asyncio
import sqlite3
from collections import OrderedDict
from contextlib import closing
from pathlib import Path


class FileIdCache:
    def __init__(self, path: str | Path, memory_limit: int = 256):
        self.path = Path(path)
        self.memory_limit = memory_limit
        self.memory: OrderedDict[str, tuple[str, bool]] = OrderedDict()

    def _remember(self, url: str, value: tuple[str, bool]) -> None:
        self.memory[url] = value
        self.memory.move_to_end(url)
        if len(self.memory) > self.memory_limit:
            self.memory.popitem(last=False)

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path, timeout=10)
        connection.execute(
            "CREATE TABLE IF NOT EXISTS sent_files ("
            "url TEXT PRIMARY KEY, file_id TEXT NOT NULL, is_video INTEGER NOT NULL)"
        )
        return connection

    def _read(self, url: str) -> tuple[str, bool] | None:
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT file_id, is_video FROM sent_files WHERE url = ?", (url,)
            ).fetchone()
        return (row[0], bool(row[1])) if row else None

    def _write(self, url: str, file_id: str, is_video: bool) -> None:
        with closing(self._connect()) as connection:
            with connection:
                connection.execute(
                    "INSERT INTO sent_files (url, file_id, is_video) VALUES (?, ?, ?) "
                    "ON CONFLICT(url) DO UPDATE SET file_id=excluded.file_id, is_video=excluded.is_video",
                    (url, file_id, int(is_video)),
                )

    def _delete(self, url: str) -> None:
        with closing(self._connect()) as connection:
            with connection:
                connection.execute("DELETE FROM sent_files WHERE url = ?", (url,))

    async def get(self, url: str) -> tuple[str, bool] | None:
        cached = self.memory.get(url)
        if cached:
            self.memory.move_to_end(url)
            return cached
        cached = await asyncio.to_thread(self._read, url)
        if cached:
            self._remember(url, cached)
        return cached

    async def put(self, url: str, file_id: str, is_video: bool) -> None:
        self._remember(url, (file_id, is_video))
        await asyncio.to_thread(self._write, url, file_id, is_video)

    async def delete(self, url: str) -> None:
        self.memory.pop(url, None)
        await asyncio.to_thread(self._delete, url)
