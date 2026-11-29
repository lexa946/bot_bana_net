import asyncio
import logging
import sqlite3
from contextlib import suppress
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.filters import Command
from aiogram.types import CallbackQuery, FSInputFile, Message
from yt_dlp.utils import DownloadError

from app.downloader import DownloadTooLarge, InstagramAccessRestricted, download_video
from app.cache import FileIdCache
from app.config import settings
from app.handlers.filters import find_video_url, video_filter
from app.keyboards.main import yes_no_keyboard
from app.messages import AnswerMessage
from app.progress import DownloadProgress

router = Router()
logger = logging.getLogger(__name__)
download_slots = asyncio.Semaphore(3)
sent_files = FileIdCache(settings.CACHE_DB_PATH)
active_requests: set[tuple[int, int]] = set()
UPLOAD_CHUNK_SIZE = 256 * 1024


@router.message(Command("help"))
async def help_message(message: Message):
    await message.answer("Пришлите ссылку на видео YouTube или Instagram. Бот скачает и отправит его после подтверждения.")


@router.message(video_filter)
async def handle_url(message: Message):
    await message.reply(AnswerMessage.NEED_DOWNLOAD, reply_markup=yes_no_keyboard())


@router.callback_query(F.data == "no")
async def delete_message(callback: CallbackQuery):
    await callback.answer()
    await callback.message.delete()


@router.callback_query(F.data == "yes")
async def download_video_callback(callback: CallbackQuery):
    key = (callback.message.chat.id, callback.message.message_id)
    if key in active_requests:
        with suppress(TelegramAPIError):
            await callback.answer()
        return
    active_requests.add(key)
    try:
        with suppress(TelegramAPIError):
            await callback.answer()
        await deliver_video(callback)
    finally:
        active_requests.discard(key)


async def remove_status(message: Message) -> None:
    try:
        await message.delete()
    except TelegramAPIError as exc:
        logger.warning("Could not remove video status: %s", type(exc).__name__)


async def deliver_video(callback: CallbackQuery):
    source = callback.message.reply_to_message
    url = find_video_url((source.text or source.caption) if source else None)
    if not url:
        await callback.message.edit_text(AnswerMessage.ERROR)
        return

    parsed = urlsplit(url)
    shorts = parsed.hostname in {"youtube.com", "www.youtube.com", "m.youtube.com"} and parsed.path.startswith("/shorts/")
    cache_url = f"https://www.youtube.com{parsed.path.rstrip('/')}" if shorts else url
    cache_key = f"telegram-mp4-v2:{cache_url}"
    try:
        cached = await sent_files.get(cache_key)
    except sqlite3.Error as exc:
        logger.error("Video cache read failed: %s", type(exc).__name__)
        cached = None
    if cached:
        file_id, is_video, quality_reduced = cached
        caption = AnswerMessage.QUALITY_REDUCED if quality_reduced else None
        try:
            if is_video:
                await callback.message.answer_video(
                    file_id, caption=caption, reply_to_message_id=source.message_id, supports_streaming=True,
                )
            else:
                await callback.message.answer_document(file_id, caption=caption, reply_to_message_id=source.message_id)
        except TelegramBadRequest:
            try:
                await sent_files.delete(cache_key)
            except sqlite3.Error as exc:
                logger.error("Video cache delete failed: %s", type(exc).__name__)
        except Exception as exc:
            logger.error("Cached video delivery failed: %s", type(exc).__name__)
            await callback.message.edit_text(AnswerMessage.ERROR)
            return
        else:
            await remove_status(callback.message)
            return

    progress = DownloadProgress(callback.message)
    with suppress(TelegramAPIError):
        await progress.start()
    delivered = False
    try:
        async with download_slots:
            with TemporaryDirectory(prefix="bana_net_") as temp_dir:
                try:
                    result = await asyncio.to_thread(
                        download_video, url, Path(temp_dir), progress.update_from_thread,
                    )
                finally:
                    await progress.stop()
                with suppress(TelegramAPIError):
                    await callback.message.edit_text("📤 Отправляю видео в чат…")
                video = FSInputFile(result.path, chunk_size=UPLOAD_CHUNK_SIZE)
                is_video = result.path.suffix.lower() == ".mp4"
                caption = AnswerMessage.QUALITY_REDUCED if result.quality_reduced else None
                if is_video:
                    sent = await callback.message.answer_video(
                        video, caption=caption, reply_to_message_id=source.message_id, supports_streaming=True,
                        width=result.width, height=result.height,
                    )
                    delivered = True
                    media = sent.video
                else:
                    sent = await callback.message.answer_document(video, caption=caption, reply_to_message_id=source.message_id)
                    delivered = True
                    media = sent.document
                if media is not None and isinstance(media.file_id, str):
                    try:
                        await sent_files.put(cache_key, media.file_id, is_video, result.quality_reduced)
                    except sqlite3.Error as exc:
                        logger.error("Video cache write failed: %s", type(exc).__name__)
        await remove_status(callback.message)
    except DownloadTooLarge:
        await progress.stop()
        await callback.message.edit_text(AnswerMessage.TOO_MUCH_SIZE)
    except InstagramAccessRestricted:
        await progress.stop()
        await callback.message.edit_text(AnswerMessage.INSTAGRAM_ACCESS_RESTRICTED)
    except DownloadError as exc:
        await progress.stop()
        description = str(exc).lower()
        if "instagram" in description and ("login" in description or "rate-limit" in description):
            await callback.message.edit_text(AnswerMessage.INSTAGRAM_LOGIN_REQUIRED)
        else:
            logger.error("Video download failed: %s", type(exc).__name__)
            await callback.message.edit_text(AnswerMessage.ERROR)
    except Exception as exc:
        await progress.stop()
        logger.error("Video delivery failed: %s", type(exc).__name__)
        if not delivered:
            await callback.message.edit_text(AnswerMessage.ERROR)
