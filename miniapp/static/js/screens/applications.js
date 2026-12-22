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
import { atUsername, emptyState, errorState, flatRow, isCoreHandledError, labelText, noticeBox, screenText } from "../ui.js";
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
let _cancelRender = null;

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

function savedFilters(key) {
  try {
    return key ? JSON.parse(sessionStorage.getItem(key)) || {} : {};
  } catch (_) {
    return {};
  }
}

function wrapText(node) {
  node.style.overflowWrap = "anywhere";
  node.style.whiteSpace = "normal";
  node.style.minWidth = "0";
  return node;
}

export async function render(root, params, ctx) {
  const { h, api, setMainButton, me } = ctx;
  const texts = applicationsTexts();
  const filterKey = me?.telegram_id != null
    ? `applications:filters:${me.telegram_id}:${me.city ?? "*"}` : null;
  const saved = savedFilters(filterKey);

  let offset = 0;
  let track = TRACK_CHIP_ORDER.some(([, value]) => value === saved.track) ? saved.track : null;
  let messenger = MESSENGER_CHIP_ORDER.some(([, value]) => value === saved.messenger) ? saved.messenger : "all";
  let changedOnly = saved.changedOnly === true;
  let flaggedOnly = saved.flaggedOnly === true;
  let queue = "pending"; // "pending" | "waitlist" — второе только пока сервер отдал чипы
  let queueChips = null;
  let pendingView = null;
  let busy = false;
  let currentCard = null;
  let filtersData = null; // последний непустой filters — чипы/шаблоны переживают пустую страницу
  let active = true;
  let loading = null;
  let rejectTrigger = null;
  _cancelRender = () => { active = false; loading?.abort(); };

  function rememberFilters() {
    if (!filterKey || queue !== "pending") return;
    try { sessionStorage.setItem(filterKey, JSON.stringify({ track, messenger, changedOnly, flaggedOnly })); }
    catch (_) { /* хранилище может быть отключено */ }
  }

  const { el: notice, say } = noticeBox(h, { kind: "warn" });
  notice.setAttribute("role", "status");
  wrapText(notice);
  const queueRow = h("div", { class: "appl-filters hidden" });
  const filtersRow = h("div", { class: "appl-filters" });
  const filterSummary = wrapText(h("summary", { text: texts.filters_label || "" }));
  filterSummary.style.minHeight = "var(--tap-min)";
  const filterDisclosure = h("details", { class: "appl-history hidden" }, filterSummary, filtersRow);
  const approveAllBtn = wrapText(h("button", { class: "btn ghost hidden", type: "button", onClick: () => openApproveAllConfirm() }));
  const cardHolder = h("div", { class: "appl-card-holder" });
  const toast = h("div", { class: "appl-toast hidden" });
  toast.style.maxWidth = "calc(100% - var(--sp-6))";

  function handledByApp(err) {
    if (!isCoreHandledError(err)) return false;
    if (active && !cardHolder.isConnected) unmount();
    return true;
  }

  let confirmKind = "approve-all";
  const approveAllConfirm = confirmBox(h, {
    cancelText: texts.undo_button || "",
    onConfirm: () => {
      approveAllConfirm.close();
      if (confirmKind === "keep") keepThis();
      else approveAll();
    },
  });
  for (const el of approveAllConfirm.children) wrapText(el);
  // D-07 (план 23-06 закрыл Known Stub 23-05): «Принять всех N» называет и число, и город —
  // `city_label` уже собранный сервером текст (miniapp/routers/applications.py), отдельной
  // строкой под count-текстом, как appr_all_confirm бота. Модуль городов выключен -> сервер
  // отдаёт `null`, строка остаётся скрытой.
  const approveAllCityLine = wrapText(h("p", { class: "faint hidden" }));
  approveAllConfirm.insertBefore(approveAllCityLine, approveAllConfirm.querySelector(".btn.danger"));
  // Строки приходят готовым текстом с сервера. textContent, не innerHTML: в имени сезона бывает < и &.
  const approveAllPast = h("div", { class: "appl-approve-past hidden" });
  approveAllConfirm.insertBefore(approveAllPast, approveAllConfirm.querySelector(".btn.danger"));

  // Phase 30 (30-05, задача 1, решение владельца №5): placeholder напоминает менеджеру, что
  // текст уедет делегату дословно (карточка причины на экране статуса, 30-UI-SPEC.md).
  const rejectReasonInput = h("textarea", {
    class: "input", rows: "2", maxlength: "500", placeholder: texts.reject_hint || "",
  });
  const rejectOwnSubmit = wrapText(h("button", {
    class: "btn danger", type: "button", text: texts.reject_button || "",
    onClick: () => submitReject(rejectReasonInput.value.trim()),
  }));
  const rejectOwnBox = h("div", { class: "field hidden" }, rejectReasonInput, rejectOwnSubmit);
  const rejectOwnToggle = wrapText(h("button", {
    class: "btn ghost", type: "button", text: texts.reject_own_reason || "",
    onClick: () => rejectOwnBox.classList.toggle("hidden"),
  }));
  const rejectTemplatesBox = h("div", { class: "appl-sheet-templates" });
  const rejectNoReasonBtn = wrapText(h("button", {
    class: "btn ghost", type: "button", text: texts.reject_no_reason || "",
    onClick: () => submitReject(""),
  }));
  const rejectCancelBtn = wrapText(h("button", {
    class: "btn ghost", type: "button", text: texts.reject_cancel || "",
    onClick: () => { if (!busy) closeRejectSheet(); },
  }));
  const { el: rejectError, say: sayRejectError } = noticeBox(h, { kind: "warn" });
  rejectError.setAttribute("role", "status");
  wrapText(rejectError);
  // D18 (квик 260904-7e7): общий компонент .sheet-backdrop/.sheet (эталон — settings.js::
  // diffBackdrop), не собственная поверхность .appl-sheet — см. комментарий у стилей ниже.
  const rejectSheet = h(
    "div", {
      class: "sheet appl-sheet", role: "dialog", "aria-modal": "true", tabindex: "-1",
      "aria-label": texts.reject_button || "",
    },
    rejectError, rejectTemplatesBox, rejectOwnToggle, rejectOwnBox, rejectNoReasonBtn, rejectCancelBtn,
  );
  const rejectBackdrop = h("div", { class: "sheet-backdrop hidden" }, rejectSheet);
  rejectBackdrop.addEventListener("click", (e) => { if (e.target === rejectBackdrop && !busy) closeRejectSheet(); });

  root.append(
    // D-04: заголовок экрана без иконки рядом — labelText (ui.js) снимает ведущий эмодзи
    // подписи раздела из реестра (без этого <h1> дублирует иконку раздела глифом «🗂»).
    wrapText(h("h1", { text: labelText(sectionLabel("applications")) })),
    notice,
    queueRow,
    filterDisclosure,
    h("div", { class: "appl-head" }, approveAllBtn),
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
      wrapText(h("span", { text: text || "", role: "status" })),
      wrapText(h("button", {
        class: "btn ghost", type: "button", text: texts.undo_button || "",
        onClick: () => { if (!busy && !loading) onUndo(); },
      })),
    );
    toast.classList.remove("hidden");
    if (seconds > 0) _toastTimer = setTimeout(hideToast, seconds * 1000);
  }

  // ── фильтры-чипы (D-08) ───────────────────────────────────────────────────────────────
  function renderFilters() {
    const activeFilter = document.activeElement?.dataset?.filter;
    queueRow.replaceChildren();
    filtersRow.replaceChildren();
    const chosen = [];
    function chipBtn(key, label, selected, onClick) {
      return wrapText(h("button", {
        class: `chip appl-filter-chip${selected ? " on" : ""}`, type: "button",
        "data-filter": key, "aria-pressed": selected ? "true" : "false",
        text: label, onClick: () => { if (!busy) onClick(); },
      }));
    }
    function filter(key, label, selected, change) {
      if (!label) return;
      if (selected && key !== "all" && key !== "messenger_all") chosen.push(label);
      filtersRow.append(chipBtn(key, label, selected, () => changeFilters(change)));
    }
    function changeFilters(change) {
      if (busy) return;
      change();
      rememberFilters();
      offset = 0;
      say("");
      load();
    }
    // Чипы очереди приходят с пустого ответа тоже: иначе в пустую «ожидают» нельзя войти в лист.
    if (queueChips) {
      if (queueChips.pending) {
        queueRow.append(chipBtn("pending", queueChips.pending, queue === "pending", () => enterQueue("pending")));
      }
      if (queueChips.waitlist) {
        queueRow.append(chipBtn("waitlist", queueChips.waitlist, queue === "waitlist", () => enterQueue("waitlist")));
      }
    }
    queueRow.classList.toggle("hidden", !queueRow.childElementCount);
    const chips = filtersData?.chips || {};
    for (const [key, value] of MESSENGER_CHIP_ORDER) {
      filter(key, chips[key], messenger === value, () => { messenger = value; });
    }
    filter("all", chips.all, track === null, () => { track = null; });
    for (const [key, value] of TRACK_CHIP_ORDER) {
      filter(key, chips[key], track === value, () => { track = value; });
    }
    filter("changed", chips.changed, changedOnly, () => { changedOnly = !changedOnly; });
    filter("flagged", chips.flagged, flaggedOnly, () => { flaggedOnly = !flaggedOnly; });
    if (track || messenger !== "all" || changedOnly || flaggedOnly) {
      filtersRow.append(wrapText(h("button", {
        class: "chip appl-filter-chip", type: "button", "data-filter": "reset", text: texts.reset_filters,
        onClick: () => changeFilters(() => {
          track = null;
          messenger = "all";
          changedOnly = false;
          flaggedOnly = false;
        }),
      })));
    }
    filterSummary.textContent = [texts.filters_label, ...chosen].filter(Boolean).join(" · ");
    filterDisclosure.classList.toggle("hidden", !filtersRow.childElementCount);
    if (activeFilter) {
      const replacement = [...filtersRow.children, ...queueRow.children].find((chip) => chip.dataset.filter === activeFilter);
      (replacement || filterSummary).focus({ preventScroll: true });
    }
  }

  function renderRejectTemplates() {
    rejectTemplatesBox.replaceChildren();
    const templates = (filtersData && filtersData.reject_templates) || [];
    for (const tpl of templates) {
      rejectTemplatesBox.append(wrapText(h("button", { class: "btn ghost", type: "button", text: tpl, onClick: () => submitReject(tpl) })));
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
    if (next !== "waitlist" && queue === "waitlist") pendingView = null;
    queue = next;
    syncQueueBack();
  }

  function syncQueueBack() {
    releaseQueueBack();
    if (rejectTrigger) _restoreQueueBack = suspendBackButton(() => { if (!busy) closeRejectSheet(); });
    else if (queue === "waitlist") _restoreQueueBack = suspendBackButton(() => enterQueue("pending"));
  }

  function enterQueue(next) {
    if (busy || next === queue) return;
    if (next === "waitlist") {
      pendingView = { offset, track, messenger, changedOnly, flaggedOnly };
      offset = 0;
    } else {
      restorePendingView();
    }
    queue = next;
    rememberFilters();
    syncQueueBack();
    say("");
    load();
  }

  function restorePendingView() {
    if (pendingView) ({ offset, track, messenger, changedOnly, flaggedOnly } = pendingView);
    else offset = 0;
    pendingView = null;
  }

  // ── шторка отказа (D-05/T-23-23, модальный лист D18): свайп влево и кнопка «❌» её только
  // ОТКРЫВАЮТ; закрывается тапом по затемнению, кнопкой «Отмена» и Escape. ──────────────────
  function onRejectKeydown(e) {
    if (e.key === "Escape" && !busy) closeRejectSheet();
    if (e.key !== "Tab") return;
    const controls = [...rejectSheet.querySelectorAll("button, textarea")].filter((el) => el.getClientRects().length);
    const edge = e.shiftKey ? controls[0] : controls.at(-1);
    if (document.activeElement === edge) {
      e.preventDefault();
      (e.shiftKey ? controls.at(-1) : controls[0]).focus();
    }
  }

  function openRejectSheet(trigger = cardHolder.querySelector(".appl-decide.reject")) {
    if (!currentCard || busy || loading || rejectTrigger) return;
    rejectTrigger = trigger;
    rejectReasonInput.value = "";
    sayRejectError("");
    rejectOwnBox.classList.add("hidden");
    rejectBackdrop.classList.remove("hidden");
    document.addEventListener("keydown", onRejectKeydown);
    _detachRejectKeys = onRejectKeydown;
    cardHolder.inert = true;
    syncQueueBack();
    (rejectTemplatesBox.querySelector("button") || rejectNoReasonBtn).focus();
  }

  function closeRejectSheet({ restoreFocus = true } = {}) {
    if (!rejectTrigger) return;
    rejectBackdrop.classList.add("hidden");
    document.removeEventListener("keydown", onRejectKeydown);
    _detachRejectKeys = null;
    cardHolder.inert = Boolean(loading);
    if (restoreFocus) rejectTrigger.focus({ preventScroll: true });
    rejectTrigger = null;
    syncQueueBack();
  }

  async function submitReject(reason) {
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
    if (busy || loading || rejectTrigger || !currentCard || !currentCard.remaining) return;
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
    if (busy || loading || !currentCard) return;
    busy = true;
    try {
      // Город менеджера в теле запроса: реальная привязка ("spb") или маркер "*" (все города,
      // сверяется сервером как ALL_CITIES) — данные протокола, не текст человеку.
      const city = me && me.city != null ? me.city : "*";
      const res = await api("/applications/approve_all", { method: "POST", body: { city } });
      if (!active) return;
      if (res.ok) {
        say("", null);
        offset = 0;
      }
      // {ok:false, reason:"already"} — кто-то опередил между диалогом и подтверждением, не
      // ошибка (T-23-26 логика): просто перечитываем очередь тем же load() ниже.
      await load();
    } catch (err) {
      if (active && !handledByApp(err)) say(errorText(err, ""), "warn");
    } finally {
      busy = false;
    }
  }

  // ── решение по одной заявке (D-04/D-05/D-06) ────────────────────────────────────────
  async function decide(action, reason) {
    if (busy || loading || !currentCard || (rejectTrigger && action !== "reject")) return;
    busy = true;
    const surface = rejectTrigger ? rejectSheet : cardHolder;
    surface.setAttribute("aria-busy", "true");
    say("");
    sayRejectError("");
    const app = currentCard.application;
    const vkOnly = app.telegram_id == null && app.vk_id != null;
    const target = vkOnly ? app.vk_id : app.telegram_id;
    const base = vkOnly
      ? `/applications/vk/${encodeURIComponent(target)}`
      : `/applications/${encodeURIComponent(target)}`;
    try {
      // Литеральные пути (не `${action}`) — тот же приём, что review.js::decide.
      const request = { method: "POST", body: {}, quietReason: "out_of_scope" };
      let res;
      if (action === "approve") {
        res = await api(`${base}/approve`, request);
      } else if (action === "waitlist") {
        res = await api(`${base}/waitlist`, request);
      } else {
        res = await api(`${base}/reject`, { ...request, body: { reason: reason || "" } });
      }
      if (!active) return;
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
      }
      // {ok:false, reason:"already"} — кто-то опередил, спокойно едем дальше.
      await load({ focusCard: true });
    } catch (err) {
      if (!active) return;
      if (err?.status === 404 || err?.reason === "out_of_scope") {
        say(errorText(err, ""), "warn");
        await load({ focusCard: true });
      } else if (!handledByApp(err)) {
        (rejectTrigger ? sayRejectError : say)(errorText(err, screenText("network_error")), "warn");
      }
    } finally {
      surface.removeAttribute("aria-busy");
      busy = false;
    }
  }

  function openKeep(dup) {
    if (busy || loading || rejectTrigger) return;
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
    if (busy || loading || !currentCard) return;
    busy = true;
    const app = currentCard.application;
    try {
      const res = await api("/applications/keep", {
        method: "POST",
        body: { telegram_id: app.telegram_id, vk_id: app.vk_id },
      });
      if (!active) return;
      if (res.undo_seconds) {
        showToast(res.toast || "", res.undo_seconds, () => undoDecision(res.decision_id));
      } else if (res.text) {
        say(res.text, "success");
      }
      await load();
    } catch (err) {
      if (active && !handledByApp(err)) say(errorText(err, screenText("network_error")), "warn");
    } finally {
      busy = false;
    }
  }

  async function undoDecision(decisionId) {
    if (busy || loading) return;
    busy = true;
    try {
      const res = await api("/applications/undo", { method: "POST", body: { decision_id: decisionId } });
      if (!active) return;
      hideToast();
      say(res.ok ? (texts.undone_toast || "") : (texts.undo_too_late || ""), res.ok ? "success" : "accent");
      offset = 0;
      await load({ focusCard: true });
    } catch (err) {
      if (!active) return;
      if (err?.status === 404) {
        hideToast();
        say(texts.undo_too_late || "", "accent");
      } else if (!handledByApp(err)) say(errorText(err, screenText("network_error")), "warn");
    } finally {
      busy = false;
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

  function answerRow({ label, value }) {
    const row = flatRow(h, { title: label, meta: value });
    for (const el of row.querySelectorAll(".flat-row-title, .flat-row-meta")) wrapText(el);
    return row;
  }

  function resumeNode(resume) {
    if (resume.kind === "file") {
      return h("a", { class: "btn ghost appl-resume-open", href: resume.url, target: "_blank", rel: "noopener" },
        icon("file-text"), wrapText(h("span", { text: texts.resume_open || "" })));
    }
    // Приёмка 17.09 (п.2): развилка резюме R2b (СкиллАп 5) — делегат дал ссылку вместо файла,
    // карточка отбора раньше эту ветку не показывала вовсе (падала в «нет резюме»). Отдельная
    // подпись кнопки (resume_open_link), не resume_open — «Открыть резюме» неточно для чужой
    // ссылки-профиля, а не файла.
    if (resume.kind === "link") {
      return h("a", { class: "btn ghost appl-resume-open", href: resume.url, target: "_blank", rel: "noopener" },
        icon("link"), wrapText(h("span", { text: texts.resume_open_link || "" })));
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
        resume.mini.map(answerRow));
    }
    return wrapText(h("p", { class: "muted", text: (resume.warning ? texts.resume_unavailable : texts.resume_none) || "" }));
  }

  // «Было → стало» — план 23-06 закрыл Known Stub 23-05: `row.when`/`row.source_label`/
  // `row.changes[].label` уже переведены сервером (services.applications._history_entry),
  // здесь нет ни одного кода колонки/источника — только готовые подписи.
  function historyChangeNode(change) {
    const changeRow = h("p", { class: "appl-history-change" },
      wrapText(h("span", { class: "appl-history-label", text: change.label || "" })),
      h("span", { class: "appl-history-values" },
        wrapText(h("span", { text: change.old != null ? String(change.old) : "" })),
        icon("chevron-right", { class: "appl-history-arrow" }),
        wrapText(h("span", { text: change.new != null ? String(change.new) : "" })),
      ),
    );
    changeRow.style.flexWrap = "wrap";
    return changeRow;
  }

  function historyEntryNode(entry) {
    const metaText = [entry.when, entry.source_label].filter(Boolean).join(" · ");
    return h("div", { class: "appl-history-entry" },
      wrapText(h("p", { class: "faint", text: metaText })),
      (entry.changes || []).map(historyChangeNode),
    );
  }

  function historyNode(history) {
    if (!history || !history.length) return null;
    return h("details", { class: "appl-history" },
      h("summary", {}, icon("history"), wrapText(h("span", { text: texts.history_label || "" }))),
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

  function draw(card, focusCard) {
    currentCard = card;
    filtersData = card.filters || filtersData;
    renderFilters();
    renderRejectTemplates();
    updateHeader(card.remaining);

    const app = card.application;
    const metaText = [atUsername(app.username), app.city_label].filter(Boolean).join(" · ");
    const badgeNodes = (card.badges || []).map((b) => wrapText(h("span", {
      class: `chip ${EDITED_BADGE_KINDS.includes(b.kind) ? "accent" : ""}`.trim(),
      text: b.text,
    })));
    const mainFieldNodes = (card.main_fields || []).map(answerRow);
    const extraFields = card.extra_fields || [];
    const extraBlock = h("div", { class: "flat-list appl-extra hidden", id: "application-extra" }, extraFields.map(answerRow));
    // Quick 260904-kk6 (D17) / 260906-52m: подпись и иконка — отдельные узлы, чтобы менять их
    // на месте после переключения, не пересобирая всю кнопку. chevron-up заведён в icons.js
    // квиком 260906-52m — теперь иконка меняется вместе с текстом и aria-expanded.
    const extraLabel = (texts.show_all || "").replace("{count}", String(extraFields.length));
    const showAllLabel = wrapText(h("span", { text: extraLabel }));
    let showAllIcon = icon("chevron-down");
    const showAllBtn = extraFields.length
      ? h("button", {
          class: "btn ghost appl-show-all", type: "button", "aria-expanded": "false", "aria-controls": extraBlock.id,
          onClick: () => {
            const nowHidden = extraBlock.classList.toggle("hidden");
            showAllBtn.setAttribute("aria-expanded", nowHidden ? "false" : "true");
            showAllLabel.textContent = nowHidden ? extraLabel : (texts.hide_all || "");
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
          dup.note ? wrapText(h("p", { class: "faint", text: dup.note })) : null,
          dup.keep_button
            ? wrapText(h("button", {
                class: "btn ghost", type: "button", text: dup.keep_button,
                onClick: () => openKeep(dup),
              }))
            : null,
        )
      : null;

    const name = wrapText(h("h2", { class: "flat-row-title", text: app.full_name || "", tabindex: "-1" }));
    const cardEl = h("article", { class: "card appl-card" },
      h("div", { class: "appl-head-row" },
        avatarNode(card.avatar),
        h("div", { class: "appl-name-block" },
          name,
          wrapText(h("div", { class: "flat-row-meta", text: metaText })),
        ),
        h("div", { class: "faint appl-position", text: `${card.position} / ${card.remaining}` }),
      ),
      badgeNodes.length ? h("div", { class: "appl-badges" }, badgeNodes) : null,
      h("div", { class: "flat-list appl-fields" }, mainFieldNodes),
      showAllBtn, extraBlock,
      h("section", { class: "appl-resume", "aria-labelledby": "application-resume" },
        wrapText(h("h3", { class: "section-title", id: "application-resume", text: texts.resume_heading || "" })),
        resumeNode(card.resume),
      ),
      historyNode(card.history),
      dupBlock,
      overlayApprove, overlayReject,
    );

    const approveBtn = decisionButton(h("button", {
      class: "btn appl-decide approve", type: "button", "aria-label": texts.approve_button || "",
      onClick: () => decide("approve"),
    }, wrapText(h("span", { text: texts.approve_button || "" }))));
    const rejectBtn = decisionButton(h("button", {
      class: "btn ghost appl-decide reject", type: "button", "aria-label": texts.reject_button || "",
      onClick: () => openRejectSheet(),
    }, wrapText(h("span", { text: texts.reject_button || "" }))));
    const waitlistBtn = card.waitlist_enabled && card.waitlist_button
      ? decisionButton(h("button", {
          class: "btn ghost appl-decide waitlist", type: "button",
          "aria-label": card.waitlist_button,
          onClick: () => decide("waitlist"),
        }, wrapText(h("span", { text: card.waitlist_button }))), true)
      : null;
    const nextBtn = decisionButton(h("button", {
      class: "btn ghost appl-next", type: "button", text: texts.next_button || "",
      onClick: () => {
        if (busy || loading || rejectTrigger) return;
        offset += 1;
        say("");
        load({ focusCard: true });
      },
    }));
    const previousBtn = offset > 0 ? decisionButton(h("button", {
      class: "btn ghost", type: "button", text: texts.previous_button || "",
      onClick: () => { if (!busy && !loading && !rejectTrigger) { offset -= 1; say(""); load({ focusCard: true }); } },
    })) : null;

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
      h("div", { class: "appl-decide-row" }, rejectBtn, approveBtn, waitlistBtn, previousBtn, nextBtn),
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
    if (focusCard) name.focus();
  }

  function decisionButton(button, fullWidth = false) {
    wrapText(button);
    button.style.flex = fullWidth ? "1 0 100%" : "1 1 7rem";
    button.style.width = "auto";
    button.style.height = "auto";
    button.style.margin = "0";
    button.style.padding = "var(--sp-2) var(--sp-3)";
    button.style.borderRadius = "var(--radius)";
    return button;
  }

  async function load({ focusCard = false } = {}) {
    if (!active) return;
    loading?.abort();
    const request = new AbortController();
    loading = request;
    setMainButton(null);
    closeRejectSheet({ restoreFocus: false });
    approveAllConfirm.close();
    currentCard = null;
    updateHeader(0);
    cardHolder.inert = true;
    cardHolder.setAttribute("aria-busy", "true");
    cardHolder.classList.add("is-loading");
    if (_detachSwipe) { _detachSwipe(); _detachSwipe = null; }
    const requestedQueue = queue;
    let card;
    let responseFilters;
    try {
      const query = new URLSearchParams({ offset: String(offset) });
      if (queue === "waitlist") query.set("queue", "waitlist");
      const queueQuery = new URLSearchParams(query);
      queueQuery.set("offset", "0");
      if (track) query.set("track", track);
      if (messenger && messenger !== "all") query.set("messenger", messenger);
      if (changedOnly) query.set("changed", "1");
      if (flaggedOnly) query.set("flagged", "1");
      card = await api(`/applications/next?${query.toString()}`, { signal: request.signal });
      if (!active || loading !== request || !cardHolder.isConnected) return;
      responseFilters = card.filters;
      if (card.empty && (track || messenger !== "all" || changedOnly || flaggedOnly)) {
        // Пустой ответ по фильтру не включает названия чипов. Прочитаем их из той же очереди.
        const unfiltered = await api(`/applications/next?${queueQuery.toString()}`, { signal: request.signal }).catch((err) => {
          if (isCoreHandledError(err)) throw err;
          return null;
        });
        responseFilters = unfiltered?.filters;
        if (unfiltered && requestedQueue === "waitlist" && unfiltered.queue !== "waitlist") card = unfiltered;
      }
    } catch (err) {
      if (!active || loading !== request || handledByApp(err) || !cardHolder.isConnected) return;
      cardHolder.replaceChildren(errorState(h, {
        me, text: errorText(err, screenText("load_error")), retry: () => load({ focusCard: true }),
      }));
      return;
    } finally {
      if (active && loading === request) {
        loading = null;
        cardHolder.inert = false;
        cardHolder.removeAttribute("aria-busy");
        cardHolder.classList.remove("is-loading");
      }
    }
    if (!active || request.signal.aborted || !cardHolder.isConnected) return;
    if (requestedQueue === "waitlist" && card.queue !== "waitlist") {
      restorePendingView();
      noteQueue(card);
      rememberFilters();
      return load({ focusCard });
    }
    if (responseFilters) {
      filtersData = responseFilters;
      const chips = filtersData.chips || {};
      const hiddenTrack = track && !chips[track];
      const hiddenMessenger = messenger !== "all" && !chips[`messenger_${messenger}`];
      const hiddenChanged = changedOnly && !chips.changed;
      const hiddenFlagged = flaggedOnly && !chips.flagged;
      if (hiddenTrack || hiddenMessenger || hiddenChanged || hiddenFlagged) {
        if (hiddenTrack) track = null;
        if (hiddenMessenger) messenger = "all";
        if (hiddenChanged) changedOnly = false;
        if (hiddenFlagged) flaggedOnly = false;
        offset = 0;
        rememberFilters();
        return load({ focusCard });
      }
    }
    noteQueue(card);
    if (card.empty) {
      updateHeader(card.remaining);
      renderFilters();
      renderRejectTemplates();
      const restart = card.remaining > 0 && texts.restart_button
        ? wrapText(h("button", {
            class: "btn secondary", type: "button", text: texts.restart_button,
            onClick: () => { if (!busy && !loading) { offset = 0; say(""); load({ focusCard: true }); } },
          }))
        : null;
      const empty = wrapText(emptyState(h, { me, text: card.empty_text || "", action: restart }));
      cardHolder.replaceChildren(empty);
      if (focusCard) {
        empty.setAttribute("tabindex", "-1");
        (restart || empty).focus();
      }
      return;
    }
    draw(card, focusCard);
  }

  await load();
}

export function unmount() {
  // Тост/побочные эффекты решения сервер довезёт сам (D-06) — здесь только визуальная уборка.
  if (_cancelRender) { _cancelRender(); _cancelRender = null; }
  releaseQueueBack();
  if (_detachSwipe) { _detachSwipe(); _detachSwipe = null; }
  if (_toastTimer) { clearTimeout(_toastTimer); _toastTimer = null; }
  // D18: экран может быть размонтирован при открытой шторке отказа — иначе слушатель Escape
  // остаётся висеть на document и переживает уход с экрана.
  if (_detachRejectKeys) { document.removeEventListener("keydown", _detachRejectKeys); _detachRejectKeys = null; }
}
