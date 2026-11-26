import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from app.cache import FileIdCache
from app.downloader import DownloadTooLarge, MAX_VIDEO_SIZE, download_video
from app.handlers.filters import find_video_url, video_filter
from app.handlers.main import UPLOAD_CHUNK_SIZE, download_video_callback
from app.instagram import InstagramLoginError, download_authenticated
from app.instagram_browser import BrowserLoginError, _proxy_options, _save_cookies, generate_cookies
from app.progress import DownloadProgress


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
    def test_browser_login_generates_cookie_file_for_yt_dlp(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            directory = Path(temp_dir)
            cookie_path = directory / "instagram_auto_cookies.txt"
            seen_options = []

            class FakeYoutubeDL:
                def __init__(self, options):
                    seen_options.append(options)

                def __enter__(self):
                    return self

                def __exit__(self, *_):
                    pass

                def download(self, urls):
                    (directory / "video.mp4").write_bytes(b"video")

            def fake_generate(path):
                path.write_text("cookies")

            with patch("app.downloader.settings.INSTAGRAM_USERNAME", "account"), patch("app.downloader.settings.INSTAGRAM_PASSWORD", "password"), patch("app.downloader.settings.INSTAGRAM_AUTO_COOKIES_FILE", str(cookie_path)), patch("app.downloader.download_authenticated", side_effect=InstagramLoginError()), patch("app.downloader.generate_cookies", side_effect=fake_generate) as generator, patch("app.downloader.yt_dlp.YoutubeDL", FakeYoutubeDL):
                download_video("https://www.instagram.com/reel/DexVgwdKzvk/", directory)
            generator.assert_called_once_with(cookie_path)
            self.assertEqual(seen_options[0]["cookiefile"], str(cookie_path))

    def test_instagram_falls_back_when_password_login_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            directory = Path(temp_dir)

            class FakeYoutubeDL:
                def __init__(self, options):
                    self.options = options

                def __enter__(self):
                    return self

                def __exit__(self, *_):
                    pass

                def download(self, urls):
                    (directory / "video.mp4").write_bytes(b"video")

            with patch("app.downloader.settings.INSTAGRAM_USERNAME", "account"), patch("app.downloader.settings.INSTAGRAM_PASSWORD", "password"), patch("app.downloader.settings.INSTAGRAM_AUTO_COOKIES_FILE", str(directory / "auto_cookies.txt")), patch("app.downloader.download_authenticated", side_effect=InstagramLoginError()), patch("app.downloader.generate_cookies", side_effect=RuntimeError("browser login rejected")), patch("app.downloader.yt_dlp.YoutubeDL", FakeYoutubeDL):
                self.assertEqual(download_video("https://www.instagram.com/reel/DexVgwdKzvk/", directory), directory / "video.mp4")

    def test_instagram_credentials_use_authenticated_client(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            directory = Path(temp_dir)
            target = directory / "video.mp4"
            target.write_bytes(b"video")
            with patch("app.downloader.settings.INSTAGRAM_USERNAME", "account"), patch("app.downloader.settings.INSTAGRAM_PASSWORD", "password"), patch("app.downloader.download_authenticated", return_value=target) as authenticated:
                self.assertEqual(download_video("https://www.instagram.com/reel/DexVgwdKzvk/", directory), target)
            authenticated.assert_called_once()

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
                self.assertEqual(download_video("https://youtu.be/abc", directory, lambda stage, percent: updates.append((stage, percent))), directory / "video.mp4")
            self.assertEqual(updates, [("Загружаю видео", 50)])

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
            self.assertEqual(await second.get("https://youtu.be/abc"), ("new-id", True))
            await second.delete("https://youtu.be/abc")
            self.assertIsNone(await FileIdCache(path).get("https://youtu.be/abc"))


class InstagramTests(unittest.TestCase):
    def test_failed_browser_login_has_cooldown(self):
        with patch("app.instagram_browser._retry_after", 0.0), patch("app.instagram_browser._generate_cookies", side_effect=BrowserLoginError("HTTP 429")) as login:
            with self.assertRaises(BrowserLoginError):
                generate_cookies(Path("unused.txt"))
            with self.assertRaises(BrowserLoginError):
                generate_cookies(Path("unused.txt"))
            self.assertEqual(login.call_count, 1)

    def test_browser_cookies_are_saved_in_netscape_format(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "cookies.txt"
            _save_cookies([{"name": "sessionid", "value": "secret", "domain": ".instagram.com", "path": "/", "secure": True, "expires": -1}], path)
            self.assertTrue(path.read_text().startswith("# Netscape HTTP Cookie File"))
            self.assertIn("sessionid", path.read_text())
            self.assertEqual(_proxy_options("socks5://user:pass@proxy.example:1080")["server"], "socks5://proxy.example:1080")

    def test_login_uses_proxy_and_reuses_saved_session(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            session_path = Path(temp_dir) / "session.json"
            events = []

            class FakeClient:
                def set_proxy(self, proxy):
                    events.append(("proxy", proxy))

                def load_settings(self, path):
                    events.append(("load", path))

                def login(self, username, password, verification_code=""):
                    events.append(("login", username, password))

                def dump_settings(self, path):
                    Path(path).write_text("session")

                def media_pk_from_url(self, url):
                    return 123

                def video_download(self, pk, folder):
                    path = folder / "video.mp4"
                    path.write_bytes(b"video")
                    return path

            with patch("app.instagram.Client", FakeClient), patch("app.instagram.settings.PROXY_URL", "socks5://proxy:1080"), patch("app.instagram.settings.INSTAGRAM_USERNAME", "account"), patch("app.instagram.settings.INSTAGRAM_PASSWORD", "password"), patch("app.instagram.settings.INSTAGRAM_SESSION_FILE", str(session_path)), patch("app.instagram._client", None):
                download_authenticated("https://www.instagram.com/reel/ABC/", Path(temp_dir))
                self.assertIn(("proxy", "socks5://proxy:1080"), events)
                self.assertIn(("login", "account", "password"), events)
                self.assertTrue(session_path.exists())
                with patch("app.instagram._client", None):
                    download_authenticated("https://www.instagram.com/reel/ABC/", Path(temp_dir))
                self.assertIn(("load", session_path), events)


class HandlerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.cache_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.cache_dir.cleanup)
        self.cache_path = Path(self.cache_dir.name) / "file_ids.sqlite3"
        cache_patch = patch("app.handlers.main.sent_files", FileIdCache(self.cache_path))
        cache_patch.start()
        self.addCleanup(cache_patch.stop)

    async def test_sends_video_to_original_chat(self):
        source = SimpleNamespace(text="https://youtu.be/abc", caption=None, message_id=42)
        message = SimpleNamespace(reply_to_message=source, edit_text=AsyncMock(), answer_video=AsyncMock(), answer_document=AsyncMock(), delete=AsyncMock())
        callback = SimpleNamespace(message=message, answer=AsyncMock())

        def fake_download(url, directory, on_progress):
            path = directory / "video.mp4"
            path.write_bytes(b"video")
            on_progress("Загружаю видео", 75)
            return path

        with patch("app.handlers.main.download_video", fake_download):
            await download_video_callback(callback)
        message.answer_video.assert_awaited_once()
        self.assertEqual(message.answer_video.await_args.args[0].chunk_size, UPLOAD_CHUNK_SIZE)
        self.assertEqual(message.answer_video.await_args.kwargs["reply_to_message_id"], 42)
        message.delete.assert_awaited_once()

    async def test_reuses_telegram_file_id_for_repeated_link(self):
        source = SimpleNamespace(text="https://youtu.be/abc", caption=None, message_id=42)
        message = SimpleNamespace(
            reply_to_message=source, edit_text=AsyncMock(),
            answer_video=AsyncMock(return_value=SimpleNamespace(video=SimpleNamespace(file_id="telegram-file-id"))),
            answer_document=AsyncMock(), delete=AsyncMock(),
        )
        callback = SimpleNamespace(message=message, answer=AsyncMock())

        def fake_download(url, directory, on_progress):
            path = directory / "video.mp4"
            path.write_bytes(b"video")
            return path

        with patch("app.handlers.main.download_video", Mock(side_effect=fake_download)) as downloader:
            await download_video_callback(callback)
            with patch("app.handlers.main.sent_files", FileIdCache(self.cache_path)):
                await download_video_callback(callback)

        self.assertEqual(downloader.call_count, 1)
        self.assertEqual(message.answer_video.await_args.args[0], "telegram-file-id")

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
