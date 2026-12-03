// Экран #/applications — отбор заявок «тиндером» (Phase 23, APP-TINDER-03/04, D-01..D-09).
// Форма зеркалит screens/review.js (очередь-«тиндер» геймификации — соседняя, её не трогаем):
// render(root, params, ctx), локальные offset/busy, say(text, kind), «переходим дальше» на
// 404/«already», 401/403/503 не перехватываются (ядро само рисует экран состояния).
//
// Отличия от review.js — продиктованы D-04..D-08:
// 1. Решение принимается СВАЙПОМ (swipe.js::attachSwipe) ИЛИ парой больших кнопок — жест не
//    подменяет кнопку, а дублирует её же действие; свайп влево ТОЛЬКО открывает шторку причины
//    (T-23-23) — решение уходит лишь после выбора шаблона/своей причины/«без причины».
// 2. После решения — тост «Отменить» на undo_seconds ИЗ ОТВЕТА сервера (не константа JS).
// 3. Фильтры-чипы (трек/«изменённые») и «Принять всех N» — своя шапка над карточкой.
//
// D-25 (0 хардкода): каждая надпись экрана — из ответа `/applications/next` (карточка/фильтры)
// или из `body.dataset.applicationsTexts` (статичные подписи кнопок/тостов — план 23-05 нашёл,
// что 23-04 их не вернул нигде, дописано в miniapp/routers/page.py::APPLICATIONS_TEXT_KEYS,
// тот же приём, что hub.js::sectionLabelsFromDom). Исключение — aria-label/alt без ключа в
// реестре: они берут ближайший по смыслу серверный текст, а не литерал (см. resumeNode/
// decide-кнопки ниже).

import { icon } from "../icons.js";
import { atUsername, emptyState, flatRow, labelText, noticeBox } from "../ui.js";
import { haptic } from "../motion.js";
import { confirmBox, errorText } from "../form.js";
import { attachSwipe } from "../swipe.js";
import { suspendBackButton } from "../app.js";

// Порядок трек-чипов после «Все» (D-08) — коды совпадают с services.applications.TRACK_FILTERS.
const TRACK_CHIP_ORDER = [["full", "full"], ["party", "party"], ["short", "short"]];
// Подписи приходят в filters.chips. «all» не шлём в запрос: очередь без параметра — все заявки.
const MESSENGER_CHIP_ORDER = [
  ["messenger_telegram", "telegram"],
  ["messenger_vk", "vk"],
  ["messenger_all", "all"],
];
// Правила автоотказа (D-20/D-23): rule_flag/auto_reject/auto_reject_cleared — тот же accent-чип,
// что и edited/resubmit/prev_reject, второй ветки рендера не заводим.
const EDITED_BADGE_KINDS = ["edited", "resubmit", "prev_reject", "rule_flag", "auto_reject", "auto_reject_cleared"];

// unmount() — отдельная функция вне render(), поэтому то, что она обязана снять (жест,
// таймер тоста), живёт на уровне модуля, а не в замыкании render().
let _detachSwipe = null;
let _toastTimer = null;
let _detachRejectKeys = null; // ссылка на onRejectKeydown, пока шторка отказа открыта (D18)
let _restoreQueueBack = null;

function releaseQueueBack() {
  if (!_restoreQueueBack) return;
  const restore = _restoreQueueBack;
  _restoreQueueBack = null;
  restore();
}

function applicationsTexts() {
  try {
    return JSON.parse(document.body.dataset.applicationsTexts || "{}");
  } catch (_) {
    return {};
  }
}

function sectionLabel(section) {
  try {
    const labels = JSON.parse(document.body.dataset.sectionLabels || "{}");
    return labels[section] || "";
  } catch (_) {
    return "";
  }
}

export async function render(root, params, ctx) {
  const { h, api, setMainButton, me } = ctx;
  const texts = applicationsTexts();

  let offset = 0;
  let track = null; // null | "full" | "party" | "short"
  let messenger = "all"; // "all" | "telegram" | "vk"
  let changedOnly = false;
  let flaggedOnly = false;
  let queue = "pending"; // "pending" | "waitlist" — второе только пока сервер отдал чипы
  let queueChips = null;
  let busy = false;
  let currentCard = null;
  let filtersData = null; // последний непустой filters — чипы/шаблоны переживают пустую страницу

  const { el: notice, say } = noticeBox(h, { kind: "warn" });
  const filtersRow = h("div", { class: "appl-filters" });
  const approveAllBtn = h("button", { class: "btn ghost hidden", type: "button", onClick: () => openApproveAllConfirm() });
  const cardHolder = h("div", { class: "appl-card-holder" });
  const toast = h("div", { class: "appl-toast hidden" });

  let confirmKind = "approve-all";
  const approveAllConfirm = confirmBox(h, {
    cancelText: texts.undo_button || "",
    onConfirm: () => {
      approveAllConfirm.close();
      if (confirmKind === "keep") keepThis();
      else approveAll();
    },
  });
  // D-07 (план 23-06 закрыл Known Stub 23-05): «Принять всех N» называет и число, и город —
  // `city_label` уже собранный сервером текст (miniapp/routers/applications.py), отдельной
  // строкой под count-текстом, как appr_all_confirm бота. Модуль городов выключен -> сервер
  // отдаёт `null`, строка остаётся скрытой.
  const approveAllCityLine = h("p", { class: "faint hidden" });
  approveAllConfirm.insertBefore(approveAllCityLine, approveAllConfirm.querySelector(".btn.danger"));
  // Строки приходят готовым текстом с сервера. textContent, не innerHTML: в имени сезона бывает < и &.
  const approveAllPast = h("div", { class: "appl-approve-past hidden" });
  approveAllConfirm.insertBefore(approveAllPast, approveAllConfirm.querySelector(".btn.danger"));

  // Phase 30 (30-05, задача 1, решение владельца №5): placeholder напоминает менеджеру, что
  // текст уедет делегату дословно (карточка причины на экране статуса, 30-UI-SPEC.md).
  const rejectReasonInput = h("textarea", {
    class: "input", rows: "2", maxlength: "500", placeholder: texts.reject_hint || "",
  });
  const rejectOwnSubmit = h("button", {
    class: "btn danger", type: "button", text: texts.reject_button || "",
    onClick: () => submitReject(rejectReasonInput.value.trim()),
  });
  const rejectOwnBox = h("div", { class: "field hidden" }, rejectReasonInput, rejectOwnSubmit);
  const rejectOwnToggle = h("button", {
    class: "btn ghost", type: "button", text: texts.reject_own_reason || "",
    onClick: () => rejectOwnBox.classList.toggle("hidden"),
  });
  const rejectTemplatesBox = h("div", { class: "appl-sheet-templates" });
  const rejectNoReasonBtn = h("button", {
    class: "btn ghost", type: "button", text: texts.reject_no_reason || "",
    onClick: () => submitReject(""),
  });
  const rejectCancelBtn = h("button", {
    class: "btn ghost", type: "button", text: texts.reject_cancel || "",
    onClick: () => closeRejectSheet(),
  });
  // D18 (квик 260904-7e7): общий компонент .sheet-backdrop/.sheet (эталон — settings.js::
  // diffBackdrop), не собственная поверхность .appl-sheet — см. комментарий у стилей ниже.
  const rejectSheet = h(
    "div", {
      class: "sheet appl-sheet", role: "dialog", "aria-modal": "true", tabindex: "-1",
      "aria-label": texts.reject_button || "",
    },
    rejectTemplatesBox, rejectOwnToggle, rejectOwnBox, rejectNoReasonBtn, rejectCancelBtn,
  );
  const rejectBackdrop = h("div", { class: "sheet-backdrop hidden" }, rejectSheet);
  rejectBackdrop.addEventListener("click", (e) => { if (e.target === rejectBackdrop) closeRejectSheet(); });

  root.append(
    // D-04: заголовок экрана без иконки рядом — labelText (ui.js) снимает ведущий эмодзи
    // подписи раздела из реестра (без этого <h1> дублирует иконку раздела глифом «🗂»).
    h("h1", { text: labelText(sectionLabel("applications")) }),
    notice,
    h("div", { class: "appl-head" }, filtersRow, approveAllBtn),
    approveAllConfirm,
    cardHolder,
    toast,
    rejectBackdrop,
  );

  // ── тост отмены (D-06): один шаг, живёт undo_seconds из ответа сервера ──────────────────
  function hideToast() {
    if (_toastTimer) { clearTimeout(_toastTimer); _toastTimer = null; }
    toast.classList.add("hidden");
    toast.replaceChildren();
  }

  function showToast(text, seconds, onUndo) {
    hideToast();
    toast.replaceChildren(
      h("span", { text: text || "" }),
      h("button", {
        class: "btn ghost", type: "button", text: texts.undo_button || "",
        onClick: () => { hideToast(); onUndo(); },
      }),
    );
    toast.classList.remove("hidden");
    if (seconds > 0) _toastTimer = setTimeout(hideToast, seconds * 1000);
  }

  // ── фильтры-чипы (D-08) ───────────────────────────────────────────────────────────────
  function renderFilters() {
    filtersRow.replaceChildren();
    function chipBtn(label, active, onClick) {
      return h("button", {
        class: `chip appl-filter-chip${active ? " on" : ""}`, type: "button",
        "aria-pressed": active ? "true" : "false", text: label, onClick,
      });
    }
    // Чипы очереди приходят с пустого ответа тоже: иначе в пустую «ожидают» нельзя войти в лист.
    if (queueChips) {
      if (queueChips.pending) {
        filtersRow.append(chipBtn(queueChips.pending, queue === "pending", () => enterQueue("pending")));
      }
      if (queueChips.waitlist) {
        filtersRow.append(chipBtn(queueChips.waitlist, queue === "waitlist", () => enterQueue("waitlist")));
      }
    }
    const chips = filtersData && filtersData.chips;
    if (!chips) return;
    for (const [key, value] of MESSENGER_CHIP_ORDER) {
      if (!chips[key]) continue;
      filtersRow.append(chipBtn(chips[key], messenger === value, () => {
        if (messenger !== value) { messenger = value; offset = 0; load(); }
      }));
    }
    if (chips.all) {
      filtersRow.append(chipBtn(chips.all, track === null, () => { if (track !== null) { track = null; offset = 0; load(); } }));
    }
    for (const [key, value] of TRACK_CHIP_ORDER) {
      if (!chips[key]) continue;
      filtersRow.append(chipBtn(chips[key], track === value, () => { if (track !== value) { track = value; offset = 0; load(); } }));
    }
    if (chips.changed) {
      filtersRow.append(chipBtn(chips.changed, changedOnly, () => { changedOnly = !changedOnly; offset = 0; load(); }));
    }
    if (chips.flagged) {
      filtersRow.append(chipBtn(chips.flagged, flaggedOnly, () => { flaggedOnly = !flaggedOnly; offset = 0; load(); }));
    }
  }

  function renderRejectTemplates() {
    rejectTemplatesBox.replaceChildren();
    const templates = (filtersData && filtersData.reject_templates) || [];
    for (const tpl of templates) {
      rejectTemplatesBox.append(h("button", { class: "btn ghost", type: "button", text: tpl, onClick: () => submitReject(tpl) }));
    }
  }

  function updateHeader(remaining) {
    // «Принять всех» переводит только pending. На листе ожидания кнопка молчит.
    if (queue === "waitlist" || !(remaining > 0 && texts.approve_all_button)) {
      approveAllBtn.classList.add("hidden");
      return;
    }
    approveAllBtn.classList.remove("hidden");
    approveAllBtn.textContent = texts.approve_all_button.replace("{count}", String(remaining));
  }

  function noteQueue(card) {
    queueChips = card && card.queue_chips ? card.queue_chips : null;
    const next = (card && card.queue) || "pending";
    if (next !== "waitlist") releaseQueueBack();
    queue = next;
  }

  function holdQueueBack(saved) {
    releaseQueueBack();
    _restoreQueueBack = suspendBackButton(() => {
      offset = saved.offset;
      track = saved.track;
      messenger = saved.messenger;
      changedOnly = saved.changedOnly;
      flaggedOnly = saved.flaggedOnly;
      queue = "pending";
      releaseQueueBack();
      say("");
      load();
    });
  }

  function enterQueue(next) {
    if (next === queue) return;
    if (next === "waitlist") {
      holdQueueBack({ offset, track, messenger, changedOnly, flaggedOnly });
      queue = "waitlist";
      offset = 0;
    } else {
      queue = "pending";
      offset = 0;
      releaseQueueBack();
    }
    say("");
    load();
  }

  // ── шторка отказа (D-05/T-23-23, модальный лист D18): свайп влево и кнопка «❌» её только
  // ОТКРЫВАЮТ; закрывается тапом по затемнению, кнопкой «Отмена» и Escape. ──────────────────
  function onRejectKeydown(e) {
    if (e.key === "Escape") closeRejectSheet();
  }

  function openRejectSheet() {
    if (!currentCard) return;
    rejectReasonInput.value = "";
    rejectOwnBox.classList.add("hidden");
    rejectBackdrop.classList.remove("hidden");
    document.addEventListener("keydown", onRejectKeydown);
    _detachRejectKeys = onRejectKeydown;
    (rejectTemplatesBox.querySelector("button") || rejectNoReasonBtn).focus();
  }

  function closeRejectSheet() {
    rejectBackdrop.classList.add("hidden");
    document.removeEventListener("keydown", onRejectKeydown);
    _detachRejectKeys = null;
  }

  async function submitReject(reason) {
    closeRejectSheet();
    await decide("reject", reason);
  }

  // ── «Принять всех N» (D-07) ──────────────────────────────────────────────────────────
  function showApproveAllPast(lines) {
    approveAllPast.replaceChildren();
    const items = Array.isArray(lines) ? lines : [];
    for (const line of items) {
      approveAllPast.append(h("p", { class: "faint", text: line }));
    }
    approveAllPast.classList.toggle("hidden", items.length === 0);
  }

  function openApproveAllConfirm() {
    if (busy || !currentCard || !currentCard.remaining) return;
    confirmKind = "approve-all";
    const count = currentCard.remaining;
    approveAllConfirm.querySelector("p").textContent = (texts.approve_all_confirm || "").replace("{count}", String(count));
    const cityLabel = currentCard.city_label || "";
    approveAllCityLine.textContent = cityLabel;
    approveAllCityLine.classList.toggle("hidden", !cityLabel);
    showApproveAllPast(currentCard.approve_all_past_seasons);
    const confirmBtn = approveAllConfirm.querySelector(".btn.danger");
    if (confirmBtn) confirmBtn.textContent = (texts.approve_all_button || "").replace("{count}", String(count));
    const cancelBtn = approveAllConfirm.querySelector(".btn.ghost");
    if (cancelBtn) cancelBtn.textContent = texts.undo_button || "";
    approveAllConfirm.open();
  }

  async function approveAll() {
    if (busy) return;
    busy = true;
    try {
      // Город менеджера в теле запроса: реальная привязка ("spb") или маркер "*" (все города,
      // сверяется сервером как ALL_CITIES) — данные протокола, не текст человеку.
      const city = me && me.city != null ? me.city : "*";
      const res = await api("/applications/approve_all", { method: "POST", body: { city } });
      if (res.ok) {
        say("", null);
        offset = 0;
      }
      // {ok:false, reason:"already"} — кто-то опередил между диалогом и подтверждением, не
      // ошибка (T-23-26 логика): просто перечитываем очередь тем же load() ниже.
      await load();
    } catch (err) {
      const msg = errorText(err, "");
      if (msg) say(msg, "warn");
    } finally {
      busy = false;
    }
  }

  // ── решение по одной заявке (D-04/D-05/D-06) ────────────────────────────────────────
  async function decide(action, reason) {
    if (busy || !currentCard) return;
    busy = true;
    const app = currentCard.application;
    const vkOnly = app.telegram_id == null && app.vk_id != null;
    const target = vkOnly ? app.vk_id : app.telegram_id;
    const base = vkOnly
      ? `/applications/vk/${encodeURIComponent(target)}`
      : `/applications/${encodeURIComponent(target)}`;
    try {
      // Литеральные пути (не `${action}`) — тот же приём, что review.js::decide.
      let res;
      if (action === "approve") {
        res = await api(`${base}/approve`, { method: "POST", body: {} });
      } else if (action === "waitlist") {
        res = await api(`${base}/waitlist`, { method: "POST", body: {} });
      } else {
        res = await api(`${base}/reject`, { method: "POST", body: { reason: reason || "" } });
      }
      if (res.ok) {
        haptic("success");
        // Quick 260904-dq1: приписка «делегат узнает в 09:00» приходит с сервера целиком
        // (D-13: ни одного русского литерала в JS) — JS только склеивает, когда она непустая.
        let toastText = res.toast || (action === "approve" ? texts.approved_toast : texts.rejected_toast);
        if (res.quiet_notice) toastText = `${toastText} · ${res.quiet_notice}`;
        // Карточка только из ВК не даёт окно «Отменить»: кнопку отмены не рисуем.
        if (res.undo_seconds) {
          showToast(toastText, res.undo_seconds, () => undoDecision(res.decision_id));
        } else {
          say(toastText, "success");
        }
        await load();
      } else {
        // {ok:false, reason:"already"} — кто-то опередил, спокойно едем дальше.
        await load();
      }
    } catch (err) {
      if (err && (err.status === 400 || err.status === 403) && err.payload && err.payload.text) {
        say(err.payload.text, "warn");
      } else if (err && err.status === 404) {
        await load();
      } else if (!(err && (err.status === 401 || err.status === 403 || err.status === 503))) {
        const msg = errorText(err, "");
        if (msg) say(msg, "warn");
      }
    } finally {
      busy = false;
    }
  }

  function openKeep(dup) {
    confirmKind = "keep";
    const paragraph = approveAllConfirm.querySelector("p");
    const danger = approveAllConfirm.querySelector(".btn.danger");
    const cancelBtn = approveAllConfirm.querySelector(".btn.ghost");
    if (paragraph) paragraph.textContent = dup.confirm || "";
    if (danger) danger.textContent = dup.confirm_button || "";
    if (cancelBtn) cancelBtn.textContent = texts.reject_cancel || "";
    approveAllCityLine.classList.add("hidden");
    approveAllPast.classList.add("hidden");
    approveAllConfirm.open();
  }

  async function keepThis() {
    if (busy || !currentCard) return;
    busy = true;
    const app = currentCard.application;
    try {
      const res = await api("/applications/keep", {
        method: "POST",
        body: { telegram_id: app.telegram_id, vk_id: app.vk_id },
      });
      if (res.undo_seconds) {
        showToast(res.toast || "", res.undo_seconds, () => undoDecision(res.decision_id));
      } else if (res.text) {
        say(res.text, "success");
      }
      await load();
    } catch (err) {
      if (err && err.payload && err.payload.text) {
        say(err.payload.text, "warn");
      } else if (!(err && (err.status === 401 || err.status === 403 || err.status === 503))) {
        const msg = errorText(err, "");
        if (msg) say(msg, "warn");
      }
    } finally {
      busy = false;
    }
  }

  async function undoDecision(decisionId) {
    if (busy) return;
    busy = true;
    try {
      const res = await api("/applications/undo", { method: "POST", body: { decision_id: decisionId } });
      say(res.ok ? (texts.undone_toast || "") : (texts.undo_too_late || ""), res.ok ? "success" : "accent");
    } catch (err) {
      const msg = errorText(err, "");
      if (msg) say(msg, "warn");
    } finally {
      busy = false;
      offset = 0;
      await load();
    }
  }

  // ── карточка (D-01/D-02/D-03) ────────────────────────────────────────────────────────
  function initialsNode(initials) {
    return h("div", { class: "appl-avatar-initials", text: initials || "" });
  }

  function avatarNode(avatar) {
    if (!avatar.url) return initialsNode(avatar.initials);
    const img = h("img", { class: "appl-avatar", alt: "", src: avatar.url });
    img.addEventListener("error", () => img.replaceWith(initialsNode(avatar.initials)));
    return img;
  }

  function resumeNode(resume) {
    if (resume.kind === "file") {
      return h("a", { class: "btn ghost appl-resume-open", href: resume.url, target: "_blank", rel: "noopener" },
        icon("file-text"), h("span", { text: texts.resume_open || "" }));
    }
    // Приёмка 17.09 (п.2): развилка резюме R2b (СкиллАп 5) — делегат дал ссылку вместо файла,
    // карточка отбора раньше эту ветку не показывала вовсе (падала в «нет резюме»). Отдельная
    // подпись кнопки (resume_open_link), не resume_open — «Открыть резюме» неточно для чужой
    // ссылки-профиля, а не файла.
    if (resume.kind === "link") {
      return h("a", { class: "btn ghost appl-resume-open", href: resume.url, target: "_blank", rel: "noopener" },
        icon("link"), h("span", { text: texts.resume_open_link || "" }));
    }
    if (resume.kind === "text") {
      return h("blockquote", { class: "appl-resume-quote pre", text: resume.text || "" });
    }
    // Приёмка 19.09 (review-260919, находка №2/№3 «Модерация»): развилка резюме — ветка
    // «мини-профиль», раньше карточка отбора о ней не знала вовсе (падала в «нет резюме»,
    // хотя текст цел в users.mini_projects/mini_portfolio/mini_direction). Подписи полей —
    // ГОТОВЫЕ строки сервера (moderation_card.mini_resume_fields), D-25: ни одного литерала
    // здесь, та же `flatRow`, что main_fields/extra_fields ниже.
    if (resume.kind === "mini" && (resume.mini || []).length) {
      return h("div", { class: "flat-list appl-resume-mini" },
        resume.mini.map((f) => flatRow(h, { title: f.label, meta: f.value })));
    }
    return h("p", { class: "muted", text: texts.resume_none || "" });
  }

  // «Было → стало» — план 23-06 закрыл Known Stub 23-05: `row.when`/`row.source_label`/
  // `row.changes[].label` уже переведены сервером (services.applications._history_entry),
  // здесь нет ни одного кода колонки/источника — только готовые подписи.
  function historyChangeNode(change) {
    return h("p", { class: "appl-history-change" },
      h("span", { class: "appl-history-label", text: change.label || "" }),
      h("span", { class: "appl-history-values" },
        h("span", { text: change.old != null ? String(change.old) : "" }),
        icon("chevron-right", { class: "appl-history-arrow" }),
        h("span", { text: change.new != null ? String(change.new) : "" }),
      ),
    );
  }

  function historyEntryNode(entry) {
    const metaText = [entry.when, entry.source_label].filter(Boolean).join(" · ");
    return h("div", { class: "appl-history-entry" },
      h("p", { class: "faint", text: metaText }),
      (entry.changes || []).map(historyChangeNode),
    );
  }

  function historyNode(history) {
    if (!history || !history.length) return null;
    return h("details", { class: "appl-history" },
      h("summary", {}, icon("history"), h("span", { text: texts.history_label || "" })),
      h("div", { class: "appl-history-list" }, history.map(historyEntryNode)),
    );
  }

  function applyCardTransform(el, overlayApprove, overlayReject, decision, raw) {
    if (decision.vertical || decision.edge) {
      el.style.transform = "";
      overlayApprove.style.opacity = "0";
      overlayReject.style.opacity = "0";
      return;
    }
    const progress = decision.progress || 0;
    el.style.transform = progress ? `translateX(${raw.dx}px) rotate(${decision.tilt || 0}deg)` : "";
    overlayApprove.style.opacity = raw.dx > 0 ? String(progress) : "0";
    overlayReject.style.opacity = raw.dx < 0 ? String(progress) : "0";
  }

  function resetCardTransform(el, overlayApprove, overlayReject) {
    el.style.transform = "";
    overlayApprove.style.opacity = "0";
    overlayReject.style.opacity = "0";
  }

  function draw(card) {
    currentCard = card;
    filtersData = card.filters || filtersData;
    renderFilters();
    renderRejectTemplates();
    updateHeader(card.remaining);

    const app = card.application;
    const metaText = [atUsername(app.username), app.city_label].filter(Boolean).join(" · ");
    const badgeNodes = (card.badges || []).map((b) => h("span", {
      class: `chip ${EDITED_BADGE_KINDS.includes(b.kind) ? "accent" : ""}`.trim(),
      text: b.text,
    }));
    const mainFieldNodes = (card.main_fields || []).map((f) => flatRow(h, { title: f.label, meta: f.value }));
    const extraFields = card.extra_fields || [];
    const extraBlock = h("div", { class: "flat-list appl-extra hidden" }, extraFields.map((f) => flatRow(h, { title: f.label, meta: f.value })));
    // Quick 260904-kk6 (D17) / 260906-52m: подпись и иконка — отдельные узлы, чтобы менять их
    // на месте после переключения, не пересобирая всю кнопку. chevron-up заведён в icons.js
    // квиком 260906-52m — теперь иконка меняется вместе с текстом и aria-expanded.
    const showAllLabel = h("span", { text: texts.show_all || "" });
    let showAllIcon = icon("chevron-down");
    const showAllBtn = extraFields.length
      ? h("button", {
          class: "btn ghost appl-show-all", type: "button", "aria-expanded": "false",
          onClick: () => {
            const nowHidden = extraBlock.classList.toggle("hidden");
            showAllBtn.setAttribute("aria-expanded", nowHidden ? "false" : "true");
            showAllLabel.textContent = nowHidden ? (texts.show_all || "") : (texts.hide_all || "");
            const nextIcon = nowHidden ? icon("chevron-down") : icon("chevron-up");
            showAllIcon.replaceWith(nextIcon);
            showAllIcon = nextIcon;
          },
        }, showAllIcon, showAllLabel)
      : null;

    const overlayApprove = h("div", { class: "appl-overlay approve", "aria-hidden": "true" }, icon("check"));
    const overlayReject = h("div", { class: "appl-overlay reject", "aria-hidden": "true" }, icon("x"));
    const dup = card.duplicate;
    const dupBlock = dup && (dup.keep_button || dup.note)
      ? h("div", { class: "appl-duplicate" },
          dup.note ? h("p", { class: "faint", text: dup.note }) : null,
          dup.keep_button
            ? h("button", {
                class: "btn ghost", type: "button", text: dup.keep_button,
                onClick: () => openKeep(dup),
              })
            : null,
        )
      : null;

    const cardEl = h("article", { class: "card appl-card" },
      h("div", { class: "appl-head-row" },
        avatarNode(card.avatar),
        h("div", { class: "appl-name-block" },
          h("div", { class: "flat-row-title", text: app.full_name || "" }),
          h("div", { class: "flat-row-meta", text: metaText }),
        ),
        h("div", { class: "faint appl-position", text: `${card.position} / ${card.remaining}` }),
      ),
      badgeNodes.length ? h("div", { class: "appl-badges" }, badgeNodes) : null,
      h("div", { class: "flat-list appl-fields" }, mainFieldNodes),
      showAllBtn, extraBlock,
      h("div", { class: "appl-resume" }, resumeNode(card.resume)),
      historyNode(card.history),
      dupBlock,
      overlayApprove, overlayReject,
    );

    const approveBtn = h("button", {
      class: "btn appl-decide approve", type: "button", "aria-label": texts.approve_button || "",
      onClick: () => decide("approve"),
    }, icon("check"));
    const rejectBtn = h("button", {
      class: "btn ghost appl-decide reject", type: "button", "aria-label": texts.reject_button || "",
      onClick: () => openRejectSheet(),
    }, icon("x"));
    const waitlistBtn = card.waitlist_enabled && card.waitlist_button
      ? h("button", {
          class: "btn ghost appl-decide waitlist", type: "button",
          "aria-label": card.waitlist_button,
          onClick: () => decide("waitlist"),
        }, card.waitlist_button)
      : null;
    const nextBtn = h("button", {
      class: "btn ghost appl-next", type: "button", text: texts.next_button || "",
      onClick: () => {
        if (cardHolder.classList.contains("is-loading")) return;
        offset += 1;
        say("");
        load();
      },
    });

    // D-04 (фикс «подложка закрывает кнопки», квик 03.09): стопка (тень следующей карточки +
    // сама карточка) — отдельная обёртка `.appl-stack-wrap`, а не прямой ребёнок cardHolder.
    // Абсолютно спозиционированная `.appl-stack` (z-index:0) в CSS-каскаде красится ПОВЕРХ
    // статичного in-flow контента (правило CSS2.1 stacking order — позиционированные потомки
    // со stack level 0 красятся над не-позиционированными block-потомками независимо от
    // порядка в DOM), поэтому ряд кнопок решения обязан быть СОСЕДОМ обёртки стопки, а не
    // третьим ребёнком того же контейнера, где стопка технически перекрывает его геометрию.
    cardHolder.replaceChildren(
      h("div", { class: "appl-stack-wrap" },
        h("div", { class: "appl-stack", "aria-hidden": "true" }),
        cardEl,
      ),
      h("div", { class: "appl-decide-row" }, rejectBtn, waitlistBtn, approveBtn, nextBtn),
    );

    if (_detachSwipe) { _detachSwipe(); _detachSwipe = null; }
    _detachSwipe = attachSwipe(cardEl, {
      onProgress: (decision, raw) => applyCardTransform(cardEl, overlayApprove, overlayReject, decision, raw),
      onCommit: (action) => {
        resetCardTransform(cardEl, overlayApprove, overlayReject);
        if (action === "approve") decide("approve");
        else openRejectSheet();
      },
      onCancel: () => resetCardTransform(cardEl, overlayApprove, overlayReject),
    });
  }

  async function load() {
    setMainButton(null);
    closeRejectSheet();
    cardHolder.classList.add("is-loading");
    let card;
    try {
      const query = new URLSearchParams({ offset: String(offset) });
      if (track) query.set("track", track);
      if (messenger && messenger !== "all") query.set("messenger", messenger);
      if (changedOnly) query.set("changed", "1");
      if (flaggedOnly) query.set("flagged", "1");
      if (queue === "waitlist") query.set("queue", "waitlist");
      card = await api(`/applications/next?${query.toString()}`);
    } catch (err) {
      cardHolder.classList.remove("is-loading");
      const msg = errorText(err, "");
      if (msg) cardHolder.replaceChildren(h("p", { class: "error-inline", text: msg }));
      return;
    }
    cardHolder.classList.remove("is-loading");
    noteQueue(card);
    if (card.empty) {
      currentCard = null;
      if (_detachSwipe) { _detachSwipe(); _detachSwipe = null; }
      updateHeader(card.remaining);
      renderFilters();
      renderRejectTemplates();
      const restart = card.remaining > 0 && texts.restart_button
        ? h("button", {
            class: "btn secondary", type: "button", text: texts.restart_button,
            onClick: () => { offset = 0; say(""); load(); },
          })
        : null;
      cardHolder.replaceChildren(emptyState(h, { me, text: card.empty_text || "", action: restart }));
      return;
    }
    draw(card);
  }

  await load();
}

export function unmount() {
  // Тост/побочные эффекты решения сервер довезёт сам (D-06) — здесь только визуальная уборка.
  releaseQueueBack();
  if (_detachSwipe) { _detachSwipe(); _detachSwipe = null; }
  if (_toastTimer) { clearTimeout(_toastTimer); _toastTimer = null; }
  // D18: экран может быть размонтирован при открытой шторке отказа — иначе слушатель Escape
  // остаётся висеть на document и переживает уход с экрана.
  if (_detachRejectKeys) { document.removeEventListener("keydown", _detachRejectKeys); _detachRejectKeys = null; }
}
