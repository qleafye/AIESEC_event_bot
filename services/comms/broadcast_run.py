"""Quick 260910-okb (BC-01..06): фоновый прогон немедленной рассылки/отзыва.

09.09 менеджер отправил «Привет» на 951 человека одним касанием и не смог остановить: кнопка
«Отмена» чистила только FSM, а `for chat_id in users_ids` крутился внутри хендлера и никого не
слушал. Ни лога, ни message_id — отозвать было нечего.

Чистый прогон БЕЗ единого импорта хендлеров (`handlers/comms/admin_broadcasts.py` импортирует этот
модуль — обратный импорт создал бы цикл). `_retry_delay` продублирован однострочно вместо
импорта из handlers (см. D-07 в handlers/comms/admin_broadcasts.py) — по той же причине.
"""
import asyncio
import logging
import time
from datetime import datetime, timedelta

from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramRetryAfter,
)
from aiogram.types import InputMediaAudio, InputMediaDocument, InputMediaPhoto, InputMediaVideo

from database.db import (
    claim_blocked_attempt,
    claim_broadcast_attempt,
    delivery_writer,
    finish_broadcast,
    list_broadcast_messages,
    record_broadcast_deliveries,
    set_broadcast_attempt,
    set_broadcast_status,
)
from services.infra.timeutil import msk_now


_ALBUM_MEDIA_CLASSES = {
    "photo": InputMediaPhoto,
    "video": InputMediaVideo,
    "document": InputMediaDocument,
    "audio": InputMediaAudio,
}


def snapshot_file(message) -> tuple[str | None, str | None]:
    """Keep the original Telegram file ID for a later explicit campaign retry."""
    photos = getattr(message, "photo", None) or []
    attachments = [("photo", photos[-1])] if photos else []
    attachments.extend((kind, getattr(message, kind, None)) for kind in ("video", "document", "audio"))
    for kind, attachment in attachments:
        file_id = getattr(attachment, "file_id", None)
        if isinstance(file_id, str) and file_id:
            return file_id, kind
    return None, None


def media_from_album_dicts(album: list[dict], important_prefix_text: str | None = None) -> list:
    """Собрать альбом из снимка и добавить пометку важности в первую подпись."""
    media = []
    for item in album:
        cls = _ALBUM_MEDIA_CLASSES.get(item.get("type"))
        if cls is None:
            continue
        caption = item.get("caption")
        if not media and important_prefix_text:
            caption = f"{important_prefix_text}\n\n{caption}" if caption else important_prefix_text
        media.append(cls(media=item["file_id"], caption=caption, parse_mode="HTML"))
    return media

logger = logging.getLogger(__name__)


def classify_send_error(exc: BaseException) -> str:
    """blocked можно повторить. failed — отказ Telegram по тексту. Остальное после вызова — сверка."""
    if isinstance(exc, TelegramRetryAfter):
        return "retry"
    text = str(exc).lower()
    if (
        isinstance(exc, TelegramForbiddenError)
        or "blocked" in text
        or "deactivated" in text
        or "bot was blocked" in text
    ):
        return "blocked"
    if isinstance(exc, TelegramBadRequest):
        return "failed"
    return "uncertain"

# BC-06: Bot API отдаёт delete_message только 48 часов с момента отправки.
REVOKE_WINDOW_HOURS = 48

# Адресные флаги остановки — по одному набору на процесс, ключ = broadcast_id, так что
# request_stop(1) не трогает параллельный прогон с bid=2.
_stop: set[int] = set()

# Живые прогоны этого процесса. Рестарт видит пустое множество: строка sending без прогона
# досылается. Пока прогон жив, второй запуск той же рассылки не стартует.
_live: set[int] = set()


def is_broadcast_live(broadcast_id: int) -> bool:
    return int(broadcast_id) in _live

# Троттлинг on_progress: не чаще раза в эти N секунд ИЛИ каждые эти N итераций — что наступит
# раньше. Здесь, а не в хендлере: run_revoke тоже им пользуется.
_PROGRESS_MIN_INTERVAL_S = 3
_PROGRESS_EVERY_N = 25

# Успешная отправка пишется в `broadcast_deliveries` сразу, на том же соединении прогона
# (`delivery_writer`), не пачкой. Иначе рестарт дослал бы уже ушедшие: в журнале их ещё нет.
# Соединение одно на цикл — открывать новое на каждого получателя больше не нужно.


# Идущие отзывы: второй тап «🗑 Да, удалить» (или кнопка со вчерашнего экрана) не должен
# запустить второй прогон по тем же парам. Захват — синхронно, без await между проверкой и
# записью, так что в одном event loop гонки нет.
_revoking: set[int] = set()


def claim_revoke(broadcast_id: int) -> bool:
    """True — отзыв захвачен этим вызовом; False — по этой рассылке отзыв уже идёт.

    Захват сбрасывает стоп-флаг: ⛔, нажатый когда-то по уже закончившейся рассылке, иначе
    погасил бы новое удаление на первом же шаге."""
    if broadcast_id in _revoking:
        return False
    _revoking.add(broadcast_id)
    clear_stop(broadcast_id)
    return True


def release_revoke(broadcast_id: int) -> None:
    """Отпустить захват, если прогон так и не стартовал (ошибка между claim и запуском)."""
    _revoking.discard(broadcast_id)


# Уже удалённое сообщение (повтор после рестарта посреди удаления, делегат удалил сам) — цель
# достигнута, в итоге не «не удалось».
_ALREADY_GONE = "message to delete not found"


def request_stop(broadcast_id: int) -> None:
    _stop.add(broadcast_id)


def is_stopped(broadcast_id: int) -> bool:
    return broadcast_id in _stop


def clear_stop(broadcast_id: int) -> None:
    _stop.discard(broadcast_id)


def can_revoke(started_at: str | None) -> bool:
    """True, если с started_at (тот же формат, что у остальных таблиц) прошло меньше
    REVOKE_WINDOW_HOURS. Пустое/нераспарсенное значение — False (fail-safe: лучше не
    показать кнопку удаления, чем дать её на неотзываемую рассылку)."""
    if not started_at:
        return False
    try:
        started = datetime.strptime(started_at, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return False
    return msk_now() - started < timedelta(hours=REVOKE_WINDOW_HOURS)


def _retry_delay(retry_after: int) -> int:
    """Продублировано из handlers/comms/admin_broadcasts.py::_retry_delay (D-07) — этот модуль не
    импортирует хендлеры (иначе handlers -> services -> handlers)."""
    return retry_after + 1


# Потолок буфера журнала: если БД не принимает записи, буфер не растёт бесконечно.
_JOURNAL_MAX_BUFFER = 200


async def _flush_journal(broadcast_id, journal: list, state: dict, final: bool = False) -> None:
    """Пишет накопленные строки журнала и очищает буфер. Сбой записи не роняет рассылку:
    после ПЕРВОГО сбоя строки остаются в буфере до следующей пачки. Если сбой повторился
    подряд, буфер перерос `_JOURNAL_MAX_BUFFER` или это последняя попытка в конце прогона —
    строки выбрасываются с `logger.error`: копить их дальше бессмысленно, а лог — единственное
    место, где видно, что отзыв этой рассылки будет неполным. `state["failures"]` — счётчик
    сбоев подряд, общий на прогон."""
    if not journal:
        return
    try:
        await record_broadcast_deliveries(list(journal))
    except Exception as e:
        state["failures"] = state.get("failures", 0) + 1
        logger.error(
            "broadcast %s: не удалось записать журнал доставки — %s строк не записано "
            "(сбой подряд №%s): %s: %s",
            broadcast_id, len(journal), state["failures"], type(e).__name__, e,
        )
        if final or state["failures"] >= 2 or len(journal) > _JOURNAL_MAX_BUFFER:
            logger.error(
                "потеряно %s строк журнала рассылки #%s — «Удалить у получателей» их не достанет",
                len(journal), broadcast_id,
            )
            journal.clear()
        return
    state["failures"] = 0
    journal.clear()


async def run_broadcast(
    broadcast_id, chat_ids, send_one, on_progress=None, on_finish=None, mute_skipped: int = 0,
    prior_delivered: int = 0, attempt_mode: str = "new", finalize: bool = True,
):
    """`send_one(chat_id)` — корутина, возвращающая СПИСОК message_id доставленных сообщений
    (одно для текста/фото, несколько для альбома). Каждый message_id пишется отдельной строкой
    в broadcast_deliveries. Один 429-ретрай на попытку; прочие исключения — blocked, цикл не
    падает. `is_stopped` проверяется в начале КАЖДОЙ итерации — стоп прерывает прогон на
    ближайшем шаге, адресно по broadcast_id.

    `mute_skipped` (форум-ночь п.7, дефолт 0): сколько получателей УЖЕ отфильтровано вызывающим
    (`handlers/comms/admin_broadcasts.py::bc_go`) до этого вызова, потому что нажали «🔕 Не присылать
    сегодня» — только прокидывается в `finish_broadcast` для отчёта, `chat_ids`/`total` сюда их
    не включают.

    `prior_delivered` — сколько получателей уже есть в журнале с прошлого прогона. В строку
    `broadcasts` они входят в `delivered`, повторно их не шлют (вызывающий их уже вычел)."""
    if is_broadcast_live(broadcast_id):
        logger.warning("broadcast %s: прогон уже идёт, второй не запускаю", broadcast_id)
        return
    _live.add(int(broadcast_id))
    try:
        await _run_broadcast(
            broadcast_id, chat_ids, send_one, on_progress, on_finish, mute_skipped, prior_delivered,
            attempt_mode, finalize,
        )
    finally:
        _live.discard(int(broadcast_id))


async def _run_broadcast(
    broadcast_id, chat_ids, send_one, on_progress, on_finish, mute_skipped: int,
    prior_delivered: int, attempt_mode: str = "new", finalize: bool = True,
):
    total = len(chat_ids)
    delivered = 0
    blocked = 0
    uncertain = 0
    stopped = False
    last_progress_ts = time.monotonic()
    journal: list[tuple[int, int, int, str]] = []
    journal_state: dict = {"failures": 0}

    # Одно соединение на весь прогон. Успех коммитится сразу — между отправками
    # транзакция не держится, и рестарт не повторяет уже ушедшее.
    async with delivery_writer():
        try:
            for i, chat_id in enumerate(chat_ids):
                if is_stopped(broadcast_id):
                    stopped = True
                    break

                if attempt_mode == "blocked":
                    claimed = await claim_blocked_attempt(broadcast_id, chat_id)
                else:
                    claimed = await claim_broadcast_attempt(broadcast_id, chat_id)
                if not claimed:
                    continue

                message_ids = None
                outcome = None
                err = None
                try:
                    message_ids = await send_one(chat_id)
                    outcome = "delivered"
                except TelegramRetryAfter as e:
                    await asyncio.sleep(_retry_delay(e.retry_after))
                    try:
                        message_ids = await send_one(chat_id)
                        outcome = "delivered"
                    except Exception as e2:
                        outcome = classify_send_error(e2)
                        err = e2
                        logger.warning(
                            "broadcast %s retry send failed for %s: %s: %s",
                            broadcast_id, chat_id, type(e2).__name__, e2,
                        )
                except Exception as e:
                    outcome = classify_send_error(e)
                    err = e
                    logger.warning(
                        "broadcast %s send failed for %s: %s: %s",
                        broadcast_id, chat_id, type(e).__name__, e,
                    )

                await set_broadcast_attempt(
                    broadcast_id, chat_id, outcome or "uncertain", str(err or "")[:300],
                )
                if outcome == "delivered":
                    delivered += 1
                    sent_at = msk_now().strftime("%Y-%m-%d %H:%M:%S")
                    for message_id in (message_ids or []):
                        journal.append((broadcast_id, chat_id, message_id, sent_at))
                    # Сразу после успеха, не пачкой: рестарт смотрит журнал и не шлёт второй раз.
                    if journal:
                        await _flush_journal(broadcast_id, journal, journal_state)
                else:
                    blocked += 1
                    if outcome == "uncertain":
                        uncertain += 1
                        if attempt_mode == "blocked":
                            stopped = True
                            break

                await asyncio.sleep(0.05)

                now = time.monotonic()
                if on_progress and (
                    now - last_progress_ts >= _PROGRESS_MIN_INTERVAL_S
                    or (i + 1) % _PROGRESS_EVERY_N == 0
                ):
                    last_progress_ts = now
                    try:
                        await on_progress(delivered, blocked, total)
                    except Exception:
                        pass
        finally:
            await _flush_journal(broadcast_id, journal, journal_state, final=True)

    status = "stopped" if stopped else "done"
    if finalize:
        await finish_broadcast(
            broadcast_id, status, delivered + prior_delivered, blocked, mute_skipped, uncertain,
        )
    clear_stop(broadcast_id)
    await _broadcast_goal(
        broadcast_id, status, delivered + prior_delivered, blocked, uncertain, total,
    )
    logger.info(
        "broadcast %s finished: status=%s delivered=%s blocked=%s",
        broadcast_id, status, delivered + prior_delivered, blocked,
    )
    if on_finish:
        await on_finish(status, delivered, blocked)


async def _broadcast_goal(broadcast_id, status: str, sent: int, blocked: int, uncertain: int, total: int) -> None:
    """Итог прогона. Предпросмотр сюда не попадает. Частичная доставка — не полный успех."""
    if total == 0 and sent == 0:
        return
    if status == "stopped" and sent == 0:
        outcome, step = "cancelled", "cancel"
    elif sent == 0:
        outcome, step = "failed", "fail"
    elif status == "stopped" or blocked or uncertain:
        outcome, step = "unknown", "fail"
    else:
        outcome, step = "succeeded", "confirm"
    try:
        from database.db import get_broadcast

        row = await get_broadcast(int(broadcast_id))
    except Exception:
        logger.warning("broadcast goal skipped", exc_info=True)
        return
    admin_id = (row or {}).get("admin_id")
    if not admin_id:
        return
    from services.chat_tracking import emit_goal

    await emit_goal(
        admin_id, "broadcast", outcome,
        channel="telegram", role="organizer",
        operation=f"bc-{int(broadcast_id)}",
        screen="broadcast", step=step,
    )


async def run_revoke(bot, broadcast_id, on_progress=None, on_finish=None, *, claimed=False):
    """Удаляет у получателей всё, что записано в broadcast_deliveries для этой рассылки.
    Любая ошибка удаления — «не удалось», цикл не падает. Тот же стоп-флаг/троттлинг/сон, что
    у run_broadcast.

    `claimed=True` — захват уже взял вызывающий (`claim_revoke` в хендлере до `_spawn`, чтобы
    второй тап не прошёл, пока задача не стартовала). Иначе захват берётся здесь, и если отзыв
    по этой рассылке уже идёт — второй прогон не начинается."""
    if not claimed and not claim_revoke(broadcast_id):
        logger.warning("broadcast %s: revoke already running, second run skipped", broadcast_id)
        return
    try:
        await _run_revoke(bot, broadcast_id, on_progress, on_finish)
    finally:
        _revoking.discard(broadcast_id)


async def _run_revoke(bot, broadcast_id, on_progress, on_finish):
    pairs = await list_broadcast_messages(broadcast_id)
    total = len(pairs)
    deleted = 0
    failed = 0
    stopped = False
    last_progress_ts = time.monotonic()

    for i, (chat_id, message_id) in enumerate(pairs):
        if is_stopped(broadcast_id):
            stopped = True
            break

        ok = False
        try:
            await bot.delete_message(chat_id, message_id)
            ok = True
        except TelegramRetryAfter as e:
            await asyncio.sleep(_retry_delay(e.retry_after))
            try:
                await bot.delete_message(chat_id, message_id)
                ok = True
            except Exception as e2:
                ok = _ALREADY_GONE in str(e2).lower()
        except Exception as e:
            ok = _ALREADY_GONE in str(e).lower()

        if ok:
            deleted += 1
        else:
            failed += 1

        await asyncio.sleep(0.05)

        now = time.monotonic()
        if on_progress and (
            now - last_progress_ts >= _PROGRESS_MIN_INTERVAL_S or (i + 1) % _PROGRESS_EVERY_N == 0
        ):
            last_progress_ts = now
            try:
                await on_progress(deleted, failed, total)
            except Exception:
                pass

    # После ⛔ часть сообщений осталась у получателей — «удалена» была бы неправдой, и кнопка
    # удаления пропала бы с карточки. Статус не трогаем: удалить остальное можно ещё раз.
    if not stopped:
        await set_broadcast_status(broadcast_id, "revoked")
    clear_stop(broadcast_id)
    logger.info(
        "broadcast %s revoke finished: deleted=%s failed=%s stopped=%s",
        broadcast_id, deleted, failed, stopped,
    )
    if on_finish:
        await on_finish(deleted, failed, stopped)
