class AnswerMessage:
    NEED_DOWNLOAD = "Скачать видео?"
    ERROR = "Не удалось скачать или отправить видео. Проверьте ссылку и попробуйте ещё раз."
    TOO_MUCH_SIZE = "Видео не влезает в лимит Telegram (50 МБ): нет подходящего варианта качества от 360p."
    QUALITY_REDUCED = "Качество снижено из-за лимита Telegram на размер видео (50 МБ)."
    INSTAGRAM_LOGIN_REQUIRED = "Instagram ограничил доступ через прокси. Попробуйте позже."
    INSTAGRAM_LOGIN_FAILED = "Instagram отклонил вход по паролю."
