import asyncio
import tempfile
import unittest
from pathlib import Path
from shutil import copyfile
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import DeleteMessage

from app.cache import FileIdCache
from app.downloader import DownloadResult, DownloadTooLarge, InstagramAccessRestricted, MAX_VIDEO_SIZE, download_video
from app.handlers.filters import find_video_url, video_filter
from app.handlers.main import UPLOAD_CHUNK_SIZE, download_video_callback
from app.progress import DownloadProgress
from app.quality import choices_for
from app.messages import AnswerMessage
from yt_dlp.utils import DownloadError


def sample_info():
    return {"duration": 60, "formats": [
        {"protocol": "https", "format_id": "v360", "ext": "mp4", "vcodec": "avc1", "acodec": "mp4a", "height": 360, "filesize": 10_000_000},
    ]}


class VideoFilterTests(unittest.TestCase):
    def test_extracts_supported_links_from_text(self):
        self.assertEqual(
            find_video_url("Посмотри https://youtu.be/abc123?t=1, пожалуйста"),
            "https://youtu.be/abc123?t=1",
        )
        self.assertEqual(
            find_video_url("https://www.instagram.com/reel/ABC123/"),
            "https://www.instagram.com/reel/ABC123/",
        )
        self.assertEqual(
            find_video_url("https://instagram.com/reel/DexVgwdKzvk?psln=MTcxZXFrYW80MzV5ZQ=="),
            "https://www.instagram.com/reel/DexVgwdKzvk/",
        )
        self.assertTrue(video_filter(SimpleNamespace(text=None, caption="https://youtube.com/shorts/abc")))

    def test_ignores_unrelated_and_impostor_domains(self):
        for url in ("https://youtube.com.evil.test/watch?v=1", "https://instagram.com/example", "just youtube.com"):
            with self.subTest(url=url):
                self.assertIsNone(find_video_url(url))


class DownloaderTests(unittest.TestCase):
    def setUp(self):
        def prepare(source, target, video_bitrate=None):
            copyfile(source, target)
            return 1080, 1920

        preparation = patch("app.downloader._prepare_mp4", side_effect=prepare)
        preparation.start()
        self.addCleanup(preparation.stop)

    def test_selects_highest_fitting_quality_before_download(self):
        info = {"duration": 120, "formats": [
            {"protocol": "https", "format_id": "1080", "ext": "mp4", "vcodec": "avc1", "acodec": "mp4a", "height": 1080, "filesize": MAX_VIDEO_SIZE + 1},
            {"protocol": "https", "format_id": "720", "ext": "mp4", "vcodec": "avc1", "acodec": "mp4a", "height": 720, "filesize": 30_000_000},
            {"protocol": "https", "format_id": "360", "ext": "mp4", "vcodec": "avc1", "acodec": "mp4a", "height": 360, "filesize": 10_000_000},
        ]}
        with tempfile.TemporaryDirectory() as temp_dir:
            directory = Path(temp_dir)
            downloaded = []

            class FakeYoutubeDL:
                def __init__(self, options):
                    self.options = options

                def __enter__(self):
                    return self

                def __exit__(self, *_):
                    pass

                def extract_info(self, url, download=False):
                    return info

                def download(self, urls):
                    downloaded.append(self.options["format"])
                    (directory / "video.mp4").write_bytes(b"video")

            with patch("app.downloader.yt_dlp.YoutubeDL", FakeYoutubeDL):
                result = download_video("https://youtu.be/abc", directory)
            self.assertEqual(downloaded, ["720"])
            self.assertTrue(result.quality_reduced)

    def test_known_oversized_formats_never_start_download(self):
        info = {"formats": [
            {"protocol": "https", "format_id": "high", "ext": "mp4", "vcodec": "avc1", "acodec": "mp4a", "height": 1080, "filesize": MAX_VIDEO_SIZE + 1},
            {"protocol": "https", "format_id": "tiny", "ext": "mp4", "vcodec": "avc1", "acodec": "mp4a", "height": 240, "filesize": 1_000_000},
        ]}

        class FakeYoutubeDL:
            def __init__(self, options):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *_):
                pass

            def extract_info(self, url, download=False):
                return info

            def download(self, urls):
                raise AssertionError("Download must not start")

        with tempfile.TemporaryDirectory() as temp_dir, patch("app.downloader.yt_dlp.YoutubeDL", FakeYoutubeDL):
            with self.assertRaises(DownloadTooLarge):
                download_video("https://youtu.be/abc", Path(temp_dir))

    def test_tries_lower_quality_when_estimate_was_too_small(self):
        info = {"formats": [
            {"protocol": "https", "format_id": "720", "ext": "mp4", "vcodec": "avc1", "acodec": "mp4a", "height": 720, "filesize_approx": 20_000_000},
            {"protocol": "https", "format_id": "360", "ext": "mp4", "vcodec": "avc1", "acodec": "mp4a", "height": 360, "filesize": 10_000_000},
        ]}
        with tempfile.TemporaryDirectory() as temp_dir:
            directory = Path(temp_dir)
            attempts = []

            class FakeYoutubeDL:
                def __init__(self, options):
                    self.options = options

                def __enter__(self):
                    return self

                def __exit__(self, *_):
                    pass

                def extract_info(self, url, download=False):
                    return info

                def download(self, urls):
                    attempts.append(self.options["format"])
                    with (directory / "video.mp4").open("wb") as target:
                        target.truncate(MAX_VIDEO_SIZE + 1 if self.options["format"] == "720" else 100)

            with patch("app.downloader.yt_dlp.YoutubeDL", FakeYoutubeDL):
                result = download_video("https://youtu.be/abc", directory)
            self.assertEqual(attempts, ["720", "360"])
            self.assertEqual(result.path.stat().st_size, 100)
            self.assertTrue(result.quality_reduced)

    def test_restricted_instagram_reports_access(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            with patch("app.downloader._download_selected", side_effect=DownloadError("This content isn't available to everyone")):
                with self.assertRaises(InstagramAccessRestricted):
                    download_video("https://www.instagram.com/reel/DgIV1NgMmI1/", Path(temp_dir))

    def test_instagram_uses_configured_cookies(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            directory = Path(temp_dir)
            seen_options = []

            class FakeYoutubeDL:
                def __init__(self, options):
                    seen_options.append(options)

                def __enter__(self):
                    return self

                def __exit__(self, *_):
                    pass

                def extract_info(self, url, download=False):
                    return sample_info()

                def download(self, urls):
                    (directory / "video.mp4").write_bytes(b"video")

            with patch("app.downloader.settings.INSTAGRAM_COOKIES_FILE", "/data/instagram_cookies.txt"), patch("app.downloader.yt_dlp.YoutubeDL", FakeYoutubeDL):
                download_video("https://www.instagram.com/reel/DexVgwdKzvk/", directory)
            self.assertEqual(seen_options[0]["cookiefile"], "/data/instagram_cookies.txt")

    def test_proxy_is_passed_and_video_is_selected(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            directory = Path(temp_dir)
            updates = []

            class FakeYoutubeDL:
                def __init__(self, options):
                    self.options = options

                def __enter__(self):
                    return self

                def __exit__(self, *_):
                    pass

                def extract_info(self, url, download=False):
                    return sample_info()

                def download(self, urls):
                    self_test.assertEqual(urls, ["https://youtu.be/abc"])
                    self_test.assertEqual(self.options["proxy"], "socks5://proxy:1080")
                    self_test.assertEqual(self.options["concurrent_fragment_downloads"], 4)
                    self.options["progress_hooks"][0]({
                        "status": "downloading", "downloaded_bytes": 500,
                        "total_bytes": 1000, "info_dict": {"vcodec": "avc1"},
                    })
                    (directory / "video.mp4").write_bytes(b"video")

            self_test = self
            with patch("app.downloader.settings.PROXY_URL", "socks5://proxy:1080"), patch("app.downloader.yt_dlp.YoutubeDL", FakeYoutubeDL):
                self.assertEqual(download_video("https://youtu.be/abc", directory, lambda stage, percent: updates.append((stage, percent))).path, directory / "video.telegram.mp4")
            self.assertIn(("Загружаю видео", 50), updates)

    def test_rejects_file_above_telegram_limit(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            directory = Path(temp_dir)

            class FakeYoutubeDL:
                def __init__(self, options):
                    pass

                def __enter__(self):
                    return self

                def __exit__(self, *_):
                    pass

                def extract_info(self, url, download=False):
                    return sample_info()

                def download(self, urls):
                    with (directory / "video.mp4").open("wb") as file:
                        file.truncate(MAX_VIDEO_SIZE + 1)

            with patch("app.downloader.yt_dlp.YoutubeDL", FakeYoutubeDL):
                with self.assertRaises(DownloadTooLarge):
                    download_video("https://youtu.be/abc", directory)


class CacheTests(unittest.IsolatedAsyncioTestCase):
    async def test_update_and_delete_survive_restart(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "cache.sqlite3"
            first = FileIdCache(path)
            await first.put("https://youtu.be/abc", "old-id", True)
            await first.put("https://youtu.be/abc", "new-id", True)
            second = FileIdCache(path)
            self.assertEqual(await second.get("https://youtu.be/abc"), ("new-id", True, False))
            await second.delete("https://youtu.be/abc")
            self.assertIsNone(await FileIdCache(path).get("https://youtu.be/abc"))

    async def test_old_database_is_migrated_and_reduced_quality_persists(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "cache.sqlite3"
            with sqlite3.connect(path) as connection:
                connection.execute("CREATE TABLE sent_files (url TEXT PRIMARY KEY, file_id TEXT NOT NULL, is_video INTEGER NOT NULL)")
                connection.execute("INSERT INTO sent_files VALUES ('old', 'old-id', 1)")
            cache = FileIdCache(path)
            self.assertEqual(await cache.get("old"), ("old-id", True, False))
            await cache.put("new", "new-id", True, True)
            self.assertEqual(await FileIdCache(path).get("new"), ("new-id", True, True))


class QualityTests(unittest.TestCase):
    def test_combines_video_and_audio_sizes(self):
        info = {"formats": [
            {"protocol": "https", "format_id": "video", "ext": "mp4", "vcodec": "avc1", "acodec": "none", "height": 720, "filesize": 45_000_000},
            {"protocol": "https", "format_id": "audio", "ext": "m4a", "vcodec": "none", "acodec": "mp4a", "filesize": 6_000_000},
            {"protocol": "https", "format_id": "small", "ext": "mp4", "vcodec": "avc1", "acodec": "mp4a", "height": 360, "filesize": 10_000_000},
        ]}
        choices, best_rank = choices_for(info, MAX_VIDEO_SIZE)
        self.assertEqual([item.selector for item in choices], ["small"])
        self.assertLess(choices[0].rank, best_rank)


class HandlerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.cache_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.cache_dir.cleanup)
        self.cache_path = Path(self.cache_dir.name) / "file_ids.sqlite3"
        cache_patch = patch("app.handlers.main.sent_files", FileIdCache(self.cache_path))
        cache_patch.start()
        self.addCleanup(cache_patch.stop)
        self.chat = SimpleNamespace(id=1)

    async def test_sends_video_to_original_chat(self):
        source = SimpleNamespace(text="https://youtu.be/abc", caption=None, message_id=42)
        message = SimpleNamespace(
            chat=self.chat, message_id=43, reply_to_message=source, edit_text=AsyncMock(),
            answer_video=AsyncMock(), answer_document=AsyncMock(),
            delete=AsyncMock(side_effect=TelegramBadRequest(
                method=DeleteMessage(chat_id=1, message_id=43), message="Message can't be deleted",
            )),
        )
        callback = SimpleNamespace(message=message, answer=AsyncMock())

        def fake_download(url, directory, on_progress):
            path = directory / "video.mp4"
            path.write_bytes(b"video")
            on_progress("Загружаю видео", 75)
            return DownloadResult(path, width=1080, height=1920)

        with patch("app.handlers.main.download_video", fake_download):
            await download_video_callback(callback)
        message.answer_video.assert_awaited_once()
        self.assertEqual(message.answer_video.await_args.args[0].chunk_size, UPLOAD_CHUNK_SIZE)
        self.assertEqual(message.answer_video.await_args.kwargs["reply_to_message_id"], 42)
        self.assertTrue(message.answer_video.await_args.kwargs["supports_streaming"])
        self.assertEqual(message.answer_video.await_args.kwargs["width"], 1080)
        self.assertEqual(message.answer_video.await_args.kwargs["height"], 1920)
        message.delete.assert_awaited_once()
        self.assertNotIn(unittest.mock.call(AnswerMessage.ERROR), message.edit_text.await_args_list)

    async def test_restricted_instagram_has_specific_message(self):
        source = SimpleNamespace(text="https://www.instagram.com/reel/DgIV1NgMmI1/", caption=None, message_id=42)
        message = SimpleNamespace(chat=self.chat, message_id=43, reply_to_message=source, edit_text=AsyncMock(), delete=AsyncMock())
        callback = SimpleNamespace(message=message, answer=AsyncMock())
        with patch("app.handlers.main.download_video", side_effect=InstagramAccessRestricted):
            await download_video_callback(callback)
        message.edit_text.assert_awaited_with(AnswerMessage.INSTAGRAM_ACCESS_RESTRICTED)

    async def test_reuses_telegram_file_id_for_repeated_link(self):
        source = SimpleNamespace(text="https://youtu.be/abc", caption=None, message_id=42)
        message = SimpleNamespace(
            chat=self.chat, message_id=43, reply_to_message=source, edit_text=AsyncMock(),
            answer_video=AsyncMock(return_value=SimpleNamespace(video=SimpleNamespace(file_id="telegram-file-id"))),
            answer_document=AsyncMock(), delete=AsyncMock(),
        )
        callback = SimpleNamespace(message=message, answer=AsyncMock())

        def fake_download(url, directory, on_progress):
            path = directory / "video.mp4"
            path.write_bytes(b"video")
            return DownloadResult(path, quality_reduced=True)

        await FileIdCache(self.cache_path).put(source.text, "old-file-id", True)
        with patch("app.handlers.main.download_video", Mock(side_effect=fake_download)) as downloader:
            await download_video_callback(callback)
            with patch("app.handlers.main.sent_files", FileIdCache(self.cache_path)):
                await download_video_callback(callback)

        self.assertEqual(downloader.call_count, 1)
        self.assertEqual(message.answer_video.await_args.args[0], "telegram-file-id")
        self.assertIn("Качество снижено", message.answer_video.await_args.kwargs["caption"])

    async def test_progress_animation_shows_percent_and_stops(self):
        message = SimpleNamespace(edit_text=AsyncMock())
        progress = DownloadProgress(message, interval=0.01)
        await progress.start()
        await asyncio.to_thread(progress.update_from_thread, "Загружаю видео", 50)
        await asyncio.sleep(0.03)
        await progress.stop()

        texts = [call.args[0] for call in message.edit_text.await_args_list]
        self.assertTrue(any("50%" in text and "🟩" in text for text in texts))
        edits_after_stop = message.edit_text.await_count
        await asyncio.sleep(0.02)
        self.assertEqual(message.edit_text.await_count, edits_after_stop)
