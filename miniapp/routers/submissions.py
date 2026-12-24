"""Phase 19 (D-03/D-05): сдача задания из Mini App — загрузка частей и финализация.

`POST /app/api/uploads` — ОДИН маршрут на два сценария (зависимость `upload_actor`):
одобренный делегат прикладывает часть сдачи ЛИБО менеджер с `moderate_game` грузит обложку
задания (план 19-06). Файл уходит через Bot API в чат САМОГО загружающего с подписью из
реестра (делегат — «копия сдачи», менеджер — «загружено из приложения»), ответ несёт
`file_id` и `part_token` — подпись сервера `HMAC(session_secret, telegram_id:kind:file_id)`.
Без неё на финализации делегат мог бы подсунуть чужой `file_id` (T-19-18). `require_section`
здесь не вешается: раздел проверяют потребители (`/submissions` — «tasks», план 19-06 —
«admin_tasks»).

Лимиты (RESEARCH Pitfall 7, D-03): единый потолок сервиса 20 МБ (`getFile` больше не отдаст
— менеджер не смог бы открыть файл из приложения), фото ≤10 МБ идёт `sendPhoto`, крупнее или
не-изображение — `sendDocument`; подпись ≤1024 (Bot API). Реальный сторож от тела произвольного
размера — `miniapp.body_limit.BodyLimitMiddleware` (ASGI-уровень, обрывает приём ДО
`request.form()`, в том числе для chunked-запроса без `Content-Length` — 260824-8qw, HG-01);
здесь остаются два эшелона подстраховки, которые не зависят от того, подключён ли middleware:
дешёвая предварительная отсечка по `Content-Length` и `_read_capped` — чтение чанками с тем же
потолком.

`POST /app/api/submissions` — зеркало `handlers.user_actions.finalize_game_submission`
(импортировать нельзя — aiogram): та же модель частей (`kind` photo|document|text|link, тот
же `content_type` первой части, тот же `ord`), `create_submission -> None` -> 409
`already_submitted` (partial UNIQUE, гонка с ботом — D-05), уведомление менеджерам — через
`miniapp_outbox` (`submission_created`), его делает бот (D-01). Время — `now_msk_naive()`
(квик 260912-mcj: та же naive-московская семья, что и `game_submissions.submitted_at`,
которую теперь пишет бот через `services.infra.timeutil.msk_now()`).

`POST /app/api/uploads?target=resume` (план 21-10, D-05, Pattern 5) — ТОТ ЖЕ маршрут, третий
сценарий: делегат с живым черновиком анкеты (`upload_actor` третья ветка, `miniapp/deps.py`)
грузит резюме. Расширение/размер проверяет `reg_engine.is_allowed_resume`/`resume_too_large`
(лимит 10 МБ — как у бота, а не общий потолок сервиса 20 МБ, RESEARCH Pattern 5), файл уходит
`sendDocument` с подписью `miniapp_upload_caption_resume`, `file_id`/имя кладутся ПРЯМО в
`reg_drafts.answers` (`upsert_reg_draft`, allowlist-колонки `resume_file_id`/`resume_file_name`
— finalize_data подхватит их тем же путём, что и текстовое резюме), реальная загрузка в
Nextcloud — заботa бота через outbox `reg_resume_upload` (веб-процесс в Nextcloud не ходит).
Общий ASGI-потолок тела маршрута (`BodyLimitMiddleware`, 20 МБ) не расширяется под резюме
отдельно — 10 МБ резюме укладываются в него с запасом, отдельной записи в таблице лимитов
`miniapp/main.py` заводить не нужно.
"""
from __future__ import annotations

import hashlib
import hmac
import io
import logging
import os
import re
import secrets
import time
from collections import OrderedDict
from dataclasses import dataclass, field

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

import domain.regform.engine as reg_engine
from domain.cities import cities_module_on, city_scope, get_setting_typed_for_city, normalize_city
from database.db import (
    add_submission_part,
    create_submission,
    get_reg_draft,
    get_task,
    get_user,
    task_title,
    upsert_reg_draft,
)
from domain.game.labels import proof_required_hint, visible_tasks_for  # Phase 32 (32-06, D-28/D-36, T-32-06-02)
from domain.game.proof import file_family, part_matches_proof, text_part_kind
from services.i18n import i18n
from services.game.city_texts import city_text  # тексты геймы и волн города делегата + {chat}
from services.amb.ambassador_waves import wave_visibility_ids  # хвост CR-03: та же пара id, что у бота
from domain.settings.schema import get_setting_typed

from miniapp import telegram_api
from miniapp.config import MAX_PARTS, MAX_TEXT_PART, MAX_UPLOAD_BYTES, MULTIPART_SLACK, PHOTO_MAX_BYTES
from miniapp.deps import Principal, UploadActor, game_gate, require_section, upload_actor
from miniapp.outbox import enqueue
from miniapp.routers.tasks import submission_state
from miniapp.telegram_api import TelegramApiError
from miniapp.timeutil import now_msk_naive

logger = logging.getLogger(__name__)
router = APIRouter()

# handlers/user_actions.py::_LEGACY_CONTENT_TYPE — content_type первой части (паритет с ботом).
LEGACY_CONTENT_TYPE = {"photo": "photo", "document": "pdf", "text": "text", "link": "link"}
FILE_KINDS = frozenset({"photo", "document"})
TEXT_KINDS = frozenset({"text", "link"})

CAPTION_MAX = 1024
READ_CHUNK = 1024 * 1024


# ── part_token ───────────────────────────────────────────────────────────────────────────

_FAMILY_MIME = {"pdf": "application/pdf", "image": "image/*", "other": "application/octet-stream"}


def make_part_token(secret: str, telegram_id: int, kind: str, file_id: str, *, family: str = "") -> str:
    prefix = f"{family}." if family else ""
    msg = f"{prefix}{telegram_id}:{kind}:{file_id}".encode()
    return prefix + hmac.new(secret.encode(), msg, hashlib.sha256).hexdigest()


def check_part_token(secret: str, telegram_id: int, kind: str, file_id: str, token: str | None) -> bool:
    if not token or not isinstance(token, str) or not token.isascii():
        return False
    family, sep, _ = token.partition(".")
    if sep and (kind != "document" or family not in _FAMILY_MIME):
        return False
    expected = make_part_token(secret, telegram_id, kind, file_id, family=family if sep else "")
    return hmac.compare_digest(expected, token)


def _too_large() -> HTTPException:
    return HTTPException(413, {"reason": "too_large", "limit": MAX_UPLOAD_BYTES})


async def _read_capped(upload) -> bytes:
    """Чанками по 1 МБ с потолком — даже если Content-Length соврал или его нет (chunked)."""
    buf = bytearray()
    while True:
        chunk = await upload.read(READ_CHUNK)
        if not chunk:
            break
        buf.extend(chunk)
        if len(buf) > MAX_UPLOAD_BYTES:
            raise _too_large()
    return bytes(buf)


# Квик 27.09: `sendPhoto` — только для форматов, которые Telegram гарантированно делает фото.
# HEIC/HEIF (камера iPhone), WebP, TIFF и прочие image/* он отвергает 400 — они сразу идут
# документом, а не «фото с последующей ошибкой».
PHOTO_CONTENT_TYPES = frozenset({"image/jpeg", "image/jpg", "image/png", "image/gif"})

# Цели загрузки, которым нужна именно ФОТО-картинка: ассет оформления настроек и обложка
# задания. Бот потом отдаёт их через `answer_photo`, и `file_id` документа там не работает —
# поэтому для них прежнее правило: любая image/* уходит `sendPhoto`, а отказ Telegram не
# подменяется документом (менеджер видит ошибку, а не молчаливую заглушку у делегатов).
IMAGE_TARGETS = frozenset({"settings_asset", "task_cover"})


def _classify_upload(content_type: str | None, size: int, target: str | None = None) -> str:
    ct = (content_type or "").split(";", 1)[0].strip().lower()
    if target in IMAGE_TARGETS:
        return "photo" if ct.startswith("image/") and size <= PHOTO_MAX_BYTES else "document"
    return "photo" if ct in PHOTO_CONTENT_TYPES and size <= PHOTO_MAX_BYTES else "document"


# Признаки в `description` Telegram, что 400 — отказ именно файлу (формат, размеры,
# повреждение), а не запросу (подпись длиннее лимита, разметка и т.п.). Только в первом
# случае делегату есть что сделать с файлом, и только тогда фото имеет смысл повторить
# документом.
FILE_REJECT_MARKERS = (
    "image_process_failed", "photo_invalid", "photo_ext_invalid", "photo_save_file_invalid",
    "photo_crop", "image_", "photo_", "document_invalid", "file_parts_invalid",
    "file is ", "file must", "wrong file", "wrong type", "type of file", "too big",
    "failed to get http url content",
)


def _is_file_rejection(exc: TelegramApiError) -> bool:
    """True, если Telegram ответил 400 из-за самого файла (см. `FILE_REJECT_MARKERS`)."""
    if exc.status != 400 or not exc.description:
        return False
    desc = exc.description.lower()
    return any(marker in desc for marker in FILE_REJECT_MARKERS)


# Отказ Telegram «писать некуда»: делегат ни разу не нажимал /start, заблокировал бота или
# удалил аккаунт. Повтор той же отправки бессмыслен — нужен чат с ботом (или ответ текстом).
NO_CHAT_MARKERS = (
    "chat not found", "bot was blocked by the user", "bot can't initiate conversation",
    "user is deactivated",
)


def _is_no_chat(exc: TelegramApiError) -> bool:
    if exc.status not in (400, 403) or not exc.description:
        return False
    desc = exc.description.lower()
    return any(marker in desc for marker in NO_CHAT_MARKERS)


LOG_VALUE_MAX = 40


def _log_safe(value: str) -> str:
    """Значение из запроса в строку лога: без управляющих символов (подделать строку лога
    переводом строки нельзя) и не длиннее `LOG_VALUE_MAX`."""
    cleaned = "".join(ch if ch.isprintable() else "?" for ch in str(value))
    return cleaned[:LOG_VALUE_MAX]


def _extract_file_id(kind: str, result: dict) -> str | None:
    if kind == "photo":
        photos = result.get("photo") or []
        if photos and isinstance(photos[-1], dict):
            return photos[-1].get("file_id")
        # Telegram мог переклассифицировать «картинку» в документ — берём что есть.
    doc = result.get("document") or {}
    return doc.get("file_id") if isinstance(doc, dict) else None


# ── GET /app/api/uploads/limits ──────────────────────────────────────────────────────────

@router.get("/app/api/uploads/limits")
async def upload_limits(actor: UploadActor = Depends(upload_actor)) -> dict:
    """Потолки и тексты для экрана сдачи — фронт не хранит ни чисел, ни текстов: проверка
    `file.size` ДО отправки показывает `miniapp_upload_too_large_text` из реестра."""
    lang, tr_map = await i18n.context(actor.telegram_id)
    lang = lang if lang in ("ru", "en") else "ru"
    upload_city = actor.city if actor.is_staff_upload else actor.event_city
    return {
        "max_bytes": MAX_UPLOAD_BYTES,
        "photo_max_bytes": PHOTO_MAX_BYTES,
        "max_parts": MAX_PARTS,
        "max_text": MAX_TEXT_PART,
        "too_large_text": await i18n.tr_setting_for_city("miniapp_upload_too_large_text", upload_city, lang, tr_map),
        "file_rejected_text": await i18n.tr_setting("miniapp_upload_file_rejected_text", lang, tr_map),
        # {name} подставляет фронт — имя файла известно только ему.
        "upload_failed_text": await i18n.tr_setting_for_city("miniapp_upload_failed_text", upload_city, lang, tr_map),
        "cover_not_image_text": await i18n.tr_setting_for_city("miniapp_upload_cover_not_image_text", upload_city, lang, tr_map),
        "empty_hint": await i18n.tr_setting_for_city(
            "game_proof_empty_hint", actor.event_city, lang, tr_map,
        ),
    }


# ── POST /app/api/uploads?target=resume — резюме (план 21-10, D-05, Pattern 5) ────────────

async def _upload_resume(request: Request, actor: UploadActor, content: bytes, filename: str,
                          content_type: str) -> dict:
    """Третий сценарий одного и того же маршрута: файл резюме кладётся ПРЯМО в
    `reg_drafts.answers` (не возвращается фронту как `file_id`/`part_token` — резюме не часть
    сдачи геймы, второго round-trip'а через `PATCH /app/api/reg/draft` не нужно)."""
    draft = await get_reg_draft(actor.telegram_id)
    if draft is None:
        raise HTTPException(404, {"reason": "no_draft"})
    lang, tr_map = await i18n.context(actor.telegram_id)
    lang = lang if lang in ("ru", "en") else "ru"
    # Phase 25 (CITYQ-02, T-25-04): отказ по режиму «только текст» ДО проверок формата/размера
    # и ДО Bot API — файл не попадает ни в Telegram, ни в reg_drafts; делегат получает «нужен
    # текст», а не «не тот формат».
    if await reg_engine.resume_mode(draft.get("event_city")) == "text_only":
        raise HTTPException(409, {
            "reason": "resume_text_only",
            "text": await i18n.tr_setting_for_city("reg_form_resume_text_only_text", draft.get("event_city"), lang, tr_map),
        })
    if not reg_engine.is_allowed_resume(filename):
        # `{formats}` — после перевода: в английском тексте тоже «PDF, DOCX»; текст менеджера
        # без плейсхолдера уходит как есть.
        text = (await i18n.tr_setting_for_city("reg_form_resume_wrong_type_text", draft.get("event_city"), lang, tr_map) or "")
        raise HTTPException(400, {
            "reason": "bad_type",
            "text": text.replace("{formats}", reg_engine.resume_formats_label()),
        })
    if reg_engine.resume_too_large(len(content)):
        raise HTTPException(413, {
            "reason": "too_large",
            "text": await i18n.tr_setting_for_city("reg_form_resume_too_large_text", draft.get("event_city"), lang, tr_map),
        })

    caption = (await get_setting_typed("miniapp_upload_caption_resume") or "")[:CAPTION_MAX]
    cfg = request.app.state.cfg
    try:
        result = await telegram_api.send_document(
            cfg, actor.telegram_id, content, filename, content_type, caption,
        )
    except TelegramApiError as exc:
        if _is_no_chat(exc):
            # Приёмка 09.10: файл кладётся отправкой в чат делегата — без чата с ботом повтор
            # не поможет никогда, «попробуй ещё раз» тут вводит в заблуждение.
            logger.info("uploads(resume): у делегата нет чата с ботом telegram_id=%s", actor.telegram_id)
            raise HTTPException(409, {
                "reason": "no_chat",
                "text": await i18n.tr_setting_for_city("reg_form_resume_no_chat_text", draft.get("event_city"), lang, tr_map),
            })
        raise HTTPException(502, {"reason": "telegram_unavailable", "detail": exc.reason})

    file_id = _extract_file_id("document", result)
    if not file_id:
        logger.warning("uploads(resume): Bot API не вернул file_id")
        raise HTTPException(502, {"reason": "telegram_unavailable", "detail": "no_file_id"})

    await upsert_reg_draft(
        actor.telegram_id,
        kind=draft["kind"],
        participant_type=draft.get("participant_type"),
        event_city=draft.get("event_city"),
        step=draft.get("step"),
        patch={"resume_file_id": file_id, "resume_file_name": filename},
        source="miniapp",
    )
    await enqueue("reg_resume_upload", {
        "telegram_id": actor.telegram_id, "file_id": file_id, "filename": filename,
    })
    return {"file_id": file_id, "filename": filename}


# ── POST /app/api/uploads ────────────────────────────────────────────────────────────────

@dataclass
class _UploadStat:
    """Что попадёт в итоговую строку лога загрузки (`upload_part`). Поля заполняются по ходу
    обработки; оборвалась она раньше — в лог уходит то, что успели узнать."""
    started: float
    target: str = "task"
    content_type: str = "—"
    ext: str = "—"
    size: int | None = None
    kind: str = "—"
    read_ms: int | None = None
    receive_ms: int | None = None
    telegram_ms: int | None = None
    total_ms: int | None = None
    # Метка загрузки для отчёта клиента (`POST /app/api/uploads/timing`): уходит заголовком
    # `X-Upload-Ref` и в конец строки лога — по ней `uploads.client:` встаёт рядом с этой строкой.
    ref: str = field(default_factory=lambda: secrets.token_hex(6))


def _ms_since(started: float) -> int:
    return int((time.monotonic() - started) * 1000)


def _log_upload(stat: _UploadStat, status: int) -> None:
    """read_ms измеряет разбор уже принятой формы. Время чтения тела до вызова
    обработчика измеряет BodyLimitMiddleware. В total_ms оно не входит."""
    def ms(value: int | None) -> str:
        return "—" if value is None else str(value)

    stat.total_ms = _ms_since(stat.started)
    logger.info(
        "uploads: target=%s content_type=%s ext=%s size=%s kind=%s status=%s read_ms=%s telegram_ms=%s total_ms=%s ref=%s",
        stat.target, stat.content_type, stat.ext, "—" if stat.size is None else stat.size, stat.kind, status,
        ms(stat.read_ms), ms(stat.telegram_ms), stat.total_ms, stat.ref,
    )


# Последние загрузки процесса: ref -> (telegram_id, stat, status). Один процесс uvicorn —
# памяти процесса хватает; после рестарта ref просто неизвестен (отчёт уйдёт с «—»).
RECENT_UPLOADS_MAX = 256
CLIENT_MS_MAX = 600_000  # 10 минут — дольше клиент всё равно не ждёт
_REF_RE = re.compile(r"[0-9a-f]{12}")
_RECENT_UPLOADS: "OrderedDict[str, tuple[int, _UploadStat, int]]" = OrderedDict()


def _remember_upload(telegram_id: int, stat: _UploadStat, status: int) -> None:
    _RECENT_UPLOADS[stat.ref] = (telegram_id, stat, status)
    while len(_RECENT_UPLOADS) > RECENT_UPLOADS_MAX:
        _RECENT_UPLOADS.popitem(last=False)


def _document_family(content: bytes, mime: str, filename: str) -> str:
    """Keep the detected type with the signed upload even if submission uses another worker."""
    if content.startswith(b"%PDF-"):
        from pypdf import PdfReader
        from pypdf.errors import PdfReadError

        try:
            reader = PdfReader(io.BytesIO(content))
            return "pdf" if reader.is_encrypted or len(reader.pages) > 0 else "other"
        except (PdfReadError, ValueError, OSError, KeyError, TypeError, IndexError, RecursionError):
            return "other"
    return "image" if file_family(mime, filename) == "image" else "other"


def _bounded_int(value, lo: int, hi: int) -> int | None:
    """Только JSON-целое (bool — подкласс int, отсекается) в диапазоне включительно."""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if lo <= value <= hi else None


@router.post("/app/api/uploads")
async def upload_part(request: Request, response: Response,
                      actor: UploadActor = Depends(upload_actor)) -> dict:
    """Часть сдачи (или обложка/ассет) уходит в чат загрузившего через Bot API.

    Квик 27.09: для сдачи задания фото — только JPEG/PNG/GIF ≤10 МБ (`PHOTO_CONTENT_TYPES`),
    остальное — документом. Ассеты настроек и обложки (`IMAGE_TARGETS`) — по прежнему правилу
    «любая image/* фото, отказ Telegram = 502», без подмены на документ. Если Telegram всё
    же отверг фото сдачи из-за файла (400), тот же файл один раз уходит документом.
    Окончательный отказ Telegram именно по файлу (400 с признаком из
    `FILE_REJECT_MARKERS`; прочие 400 — 502 и запись в лог) — HTTP 400 `file_rejected` с
    текстом реестра `miniapp_upload_file_rejected_text` (делегату есть что сделать);
    недоступность (сеть, 5xx, не-JSON) — прежний 502 `telegram_unavailable`. В лог — только
    content_type, расширение и размер (без имени файла и содержимого) — одной строкой в конце
    обработки, вместе с длительностью приёма тела и отправки в Telegram (`_log_upload`)."""
    stat = _UploadStat(started=time.monotonic(), target=_log_safe(request.query_params.get("target") or "task"))
    stat.receive_ms = getattr(request.state, "upload_receive_ms", None)
    status = 500
    try:
        result = await _upload_part(request, actor, stat)
        status = 200
        response.headers["X-Upload-Ref"] = stat.ref
        return result
    except HTTPException as exc:
        status = exc.status_code
        exc.headers = {**(exc.headers or {}), "X-Upload-Ref": stat.ref}
        raise
    finally:
        _log_upload(stat, status)
        _remember_upload(actor.telegram_id, stat, status)


@router.post("/app/api/uploads/timing", status_code=204)
async def upload_timing(request: Request, actor: UploadActor = Depends(upload_actor)) -> Response:
    """Отчёт Mini App о времени загрузки со стороны телефона (backlog п.25).

    Клиент меряет fetch целиком. Для сдачи задания отдельно сообщает время подготовки
    файла с ожиданием очереди сжатия. Время чтения тела в middleware предшествует
    обработчику и не входит в total_ms. Разница client_ms и total_ms включает также
    буферизацию, проверку прав и возврат ответа. Ответ всегда 204 без тела,
    клиенту показывать нечего, поэтому битое тело — не 422, а строка с «—».

    Серверные поля берутся из `_RECENT_UPLOADS` только для СВОЕЙ загрузки (telegram_id
    совпадает) — чужой ref ничего не раскрывает и запись владельца не трогает."""
    try:
        payload = await request.json()
    except Exception:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}

    raw_ref = payload.get("ref")
    entry = None
    if isinstance(raw_ref, str) and _REF_RE.fullmatch(raw_ref):
        found = _RECENT_UPLOADS.get(raw_ref)
        if found is not None and found[0] == actor.telegram_id:
            entry = _RECENT_UPLOADS.pop(raw_ref)

    def show(value) -> str:
        return "—" if value is None else str(value)

    client_ms = _bounded_int(payload.get("client_ms"), 0, CLIENT_MS_MAX)
    if entry is not None:
        _, stat, status = entry
        ref, target, size = stat.ref, stat.target, stat.size
        read_ms, telegram_ms, total_ms = stat.read_ms, stat.telegram_ms, stat.total_ms
    else:
        ref = None
        raw_target = payload.get("target")
        target = _log_safe(raw_target) if isinstance(raw_target, str) and raw_target else "task"
        size = _bounded_int(payload.get("size"), 0, MAX_UPLOAD_BYTES + MULTIPART_SLACK)
        status = _bounded_int(payload.get("status"), 0, 599)
        read_ms = telegram_ms = total_ms = None
    prepare_ms = _bounded_int(payload.get("prepare_ms"), 0, CLIENT_MS_MAX)
    if entry is not None and prepare_ms is not None:
        logger.info(
            "uploads.stages: ref=%s prepare_ms=%s receive_ms=%s",
            ref, prepare_ms, show(stat.receive_ms),
        )
    logger.info(
        "uploads.client: ref=%s target=%s size=%s status=%s read_ms=%s telegram_ms=%s total_ms=%s client_ms=%s",
        show(ref), target, show(size), show(status), show(read_ms), show(telegram_ms), show(total_ms),
        show(client_ms),
    )
    return Response(status_code=204)


async def _upload_part(request: Request, actor: UploadActor, stat: _UploadStat) -> dict:
    length = request.headers.get("content-length")
    if length and length.isdigit() and int(length) > MAX_UPLOAD_BYTES + MULTIPART_SLACK:
        raise _too_large()

    form = await request.form()
    upload = form.get("file")
    if upload is None or not hasattr(upload, "read"):
        raise HTTPException(400, {"reason": "no_file"})
    content = await _read_capped(upload)
    stat.read_ms = _ms_since(stat.started)
    if not content:
        raise HTTPException(400, {"reason": "no_file"})

    filename = (upload.filename or "file")[:255]
    content_type = upload.content_type or "application/octet-stream"
    stat.content_type = _log_safe(content_type)
    stat.ext = _log_safe(os.path.splitext(filename)[1].lower() or "—")
    stat.size = len(content)

    target = request.query_params.get("target")
    if target == "resume":
        stat.kind = "document"
        tg_started = time.monotonic()
        try:
            return await _upload_resume(request, actor, content, filename, content_type)
        finally:
            stat.telegram_ms = _ms_since(tg_started)

    kind = _classify_upload(upload.content_type, len(content), target)
    # Quick 260904-8o3 Task 2 (E3): `is_staff_upload` из `deps.upload_actor` отвечает на
    # вопрос «прошёл ли делегатский гейт», а не «зачем грузим» — менеджер, который сам
    # одновременно одобренный делегат (владелец, тестировщица), по нему ВСЕГДА делегат, тогда
    # ассет оформления настроек уходил бы с подписью про сдачу задания. Контекст загрузки
    # приходит от клиента явно (`target=settings_asset`, screens/settings.js::handleFileUpload);
    # порядок веток не трогаем — он же обслуживает резюме (выше) и сдачу геймы (staff/delegate).
    if target == "settings_asset":
        if "settings" not in actor.caps:
            raise HTTPException(403, {"reason": "not_editable"})
        caption_key = "miniapp_upload_caption_settings"
    else:
        caption_key = "miniapp_upload_caption_staff" if actor.is_staff_upload else "miniapp_upload_caption_delegate"
    caption_city = actor.city if actor.is_staff_upload else actor.event_city
    caption = (await get_setting_typed_for_city(caption_key, caption_city) or "")[:CAPTION_MAX]

    cfg = request.app.state.cfg
    tg_started = time.monotonic()
    try:
        result = None
        if kind == "photo":
            try:
                result = await telegram_api.send_photo(
                    cfg, actor.telegram_id, content, filename, content_type, caption,
                )
            except TelegramApiError as exc:
                if not _is_file_rejection(exc) or target in IMAGE_TARGETS:
                    raise
                # Telegram отверг картинку как фото — ровно один повтор документом.
                logger.warning(
                    "uploads: Telegram отверг фото (content_type=%s), шлём документом", content_type,
                )
                kind = "document"
        if result is None:
            result = await telegram_api.send_document(
                cfg, actor.telegram_id, content, filename, content_type, caption,
            )
    except TelegramApiError as exc:
        if _is_file_rejection(exc) and target not in IMAGE_TARGETS:
            lang, tr_map = await i18n.context(actor.telegram_id)
            lang = lang if lang in ("ru", "en") else "ru"
            raise HTTPException(400, {
                "reason": "file_rejected",
                "text": await i18n.tr_setting("miniapp_upload_file_rejected_text", lang, tr_map),
            })
        if exc.status == 400:
            # Отказ не файлу (например, подпись из реестра длиннее лимита) — «сохраните как
            # JPG» тут не поможет; описание Telegram уже в логе telegram_api, дублируем с целью.
            logger.warning(
                "uploads: Telegram отклонил запрос не из-за файла (target=%s): %s",
                _log_safe(target or "task"), exc.description or "—",
            )
        raise HTTPException(502, {"reason": "telegram_unavailable", "detail": exc.reason})
    finally:
        stat.telegram_ms = _ms_since(tg_started)
        stat.kind = kind

    file_id = _extract_file_id(kind, result)
    if not file_id:
        logger.warning("uploads: Bot API не вернул file_id (kind=%s)", kind)
        raise HTTPException(502, {"reason": "telegram_unavailable", "detail": "no_file_id"})
    family = _document_family(content, content_type, filename) if kind == "document" else ""
    # Если фото ушло как документ (Telegram сам решил) — kind остаётся тем, что мы
    # отправили: менеджер в боте соберёт медиа-группу по kind части.
    return {
        "kind": kind,
        "content": file_id,
        "part_token": make_part_token(cfg.session_secret, actor.telegram_id, kind, file_id, family=family),
    }


# ── POST /app/api/submissions ────────────────────────────────────────────────────────────

class PartIn(BaseModel):
    kind: str
    content: str = ""
    part_token: str | None = None
    caption: str | None = None


class SubmissionIn(BaseModel):
    task_id: int
    parts: list[PartIn] = Field(default_factory=list)


def _normalize_part(p: PartIn) -> dict:
    if p.kind in FILE_KINDS:
        return {"kind": p.kind, "content": p.content, "caption": (p.caption or None) and p.caption[:CAPTION_MAX]}
    if p.kind in TEXT_KINDS:
        text = p.content or ""
        # Та же классификация, что `_classify_part`: ссылка — по префиксу, независимо от
        # того, что прислал фронт.
        kind = text_part_kind(text)
        return {"kind": kind, "content": text[:MAX_TEXT_PART], "caption": None}
    raise HTTPException(400, {"reason": "bad_part", "kind": p.kind})


async def _submit_goal(p, task_id: int, outcome: str) -> None:
    from services.chat_tracking import emit_goal

    await emit_goal(
        p.telegram_id, "task_submit", outcome,
        channel="miniapp", role="participant",
        operation=f"task-{int(task_id)}",
        step="submit", screen="submissions",
        via="cookie" if getattr(p, "via", None) == "cookie" else None,
    )


@router.post("/app/api/submissions")
async def create_submission_route(
    body: SubmissionIn, request: Request,
    p: Principal = Depends(game_gate),
    _: Principal = Depends(require_section("tasks")),
) -> dict:
    cfg = request.app.state.cfg
    lang, tr_map = await i18n.context(p.telegram_id)
    lang = lang if lang in ("ru", "en") else "ru"
    task = await get_task(body.task_id)
    if task is None or task.get("archived_at"):
        raise HTTPException(404, {"reason": "task_not_found"})
    user = await get_user(p.telegram_id)
    # WR-06 (бот, mytask_submit_start): задание другого города для делегата не существует.
    if await cities_module_on() and task.get("event_city"):
        if normalize_city((user or {}).get("event_city")) != normalize_city(task["event_city"]):
            raise HTTPException(404, {"reason": "task_not_found"})
    # Rule 2 (32-06, D-28/D-36, T-32-06-02): «сдать» — третья поверхность, где живёт задание;
    # список и карточка уже перепроверяют видимость, но прямой POST по `task_id` их обходит
    # так же, как обходил бы прямой callback в боте — без этой проверки амбассадорское задание
    # (или задание чужой волны) можно сдать, зная только его id, минуя список вовсе.
    # Хвост CR-03 (32-FIX-common-2): `wave_visibility_ids` считает ОБЕ пары id (доступные
    # амбассадору волны и волны, которые прямо сейчас идут для кого угодно) — раньше здесь
    # считался только `eligible_wave_ids`, и только для амбассадора, поэтому задание черновой
    # или ещё не начавшейся волны с `audience="all"` можно было сдать обычному делегату.
    is_ambassador = bool(user and user.get("is_ambassador"))
    scope = city_scope(normalize_city((user or {}).get("event_city"))) if await cities_module_on() else None
    wave_ids, open_ids = await wave_visibility_ids(user, city_scope=scope)
    if not visible_tasks_for(
        [task], is_ambassador=is_ambassador, eligible_wave_ids=wave_ids, open_wave_ids=open_ids,
    ):
        raise HTTPException(404, {"reason": "task_not_found"})

    city = (user or {}).get("event_city")
    if not body.parts:
        raise HTTPException(400, {
            "reason": "empty",
            "hint": await i18n.tr_setting_for_city("game_proof_empty_hint", city, lang, tr_map),
        })
    if len(body.parts) > MAX_PARTS:
        raise HTTPException(400, {"reason": "too_many_parts", "limit": MAX_PARTS})

    parts = []
    for raw in body.parts:
        part = _normalize_part(raw)
        if part["kind"] in FILE_KINDS:
            if not part["content"] or not check_part_token(
                cfg.session_secret, p.telegram_id, part["kind"], part["content"], raw.part_token,
            ):
                raise HTTPException(403, {"reason": "bad_part_token"})
            family = raw.part_token.partition(".")[0]
            part["mime"] = _FAMILY_MIME.get(family)
        parts.append(part)

    if any(
        not part_matches_proof(
            task.get("proof_type"), part["kind"],
            mime=part.get("mime"), filename=part.get("filename"),
        )
        for part in parts
    ):
        raise HTTPException(400, {
            "reason": "wrong_proof",
            "hint": await proof_required_hint(task.get("proof_type"), city, lang=lang, tr_map=tr_map),
        })

    state = await submission_state(task["id"], p.telegram_id, city)
    if state["status"] in ("pending", "approved"):
        await _submit_goal(p, task["id"], "already_processed")
        raise HTTPException(409, {"reason": "already_submitted"})
    if not state["can_submit"]:
        raise HTTPException(409, {"reason": "resubmit_limit", "limit": state["limit"]})

    first = parts[0]
    submission_id = await create_submission(
        task["id"], p.telegram_id,
        content_type=LEGACY_CONTENT_TYPE.get(first["kind"], "text"),
        content=first["content"] or "",
        submitted_at=now_msk_naive().strftime("%Y-%m-%d %H:%M:%S"),
    )
    if submission_id is None:
        # T-09-01/D-05: гонка с ботом — индекс отверг вторую активную сдачу.
        await _submit_goal(p, task["id"], "already_processed")
        raise HTTPException(409, {"reason": "already_submitted"})

    for i, part in enumerate(parts):
        await add_submission_part(submission_id, i, part["kind"], part["content"], part["caption"])

    submitter_name = (user or {}).get("full_name") or str(p.telegram_id)
    await enqueue("submission_created", {
        "submission_id": submission_id,
        "user_id": p.telegram_id,
        "task_id": task["id"],
        "task_text": task["text"],  # бот прежней версии читает только его
        "task_title": task_title(task),
        "submitter_name": submitter_name,
    })
    from miniapp.interaction import note_change
    note_change(p, "submissions", "submit_task", changed=True)
    await _submit_goal(p, task["id"], "succeeded")
    return {
        "submission_id": submission_id,
        "accepted_text": await city_text("game_submit_accepted_text", p.telegram_id, lang=lang, tr_map=tr_map),
    }
