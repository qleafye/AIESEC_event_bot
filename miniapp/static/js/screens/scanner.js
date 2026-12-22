// Экран «Сканер» (Phase 12/форум-ночь п.5, FORUM-CHECKIN.md, D-08/D-11/D-12/D-13/D-18..D-20,
// идея №9): отметка на форуме. Основной путь — Telegram.WebApp.showScanQrPopup. Колбэк
// qrTextReceived САМ по себе синхронный (Telegram зовёт его сразу после чтения QR, до любого
// ответа сервера) — решение «закрыть/оставить попап» по факту (🟢 new/moved / 🟡 duplicate /
// 🔴 отказ) известно только ПОСЛЕ асинхронного /checkin/scan. Поэтому колбэк всегда возвращает
// false (попап не закрывается сам), а закрытие делает submitScan() явным
// вызовом `tg.closeScanQrPopup()`, когда ответ уже пришёл (квик A3). Камера остаётся
// открытой на отметке (new/moved), на «уже был», на чужой картинке и на магазине —
// следующий человек сканируется без повторного тапа «Сканировать». Вибрация различает
// исход: зелёная — отмечен, жёлтая — уже был, красная — картинка не пропуск.
// Попап закрывается, только если на плашке есть действие или отказ, который надо
// прочитать: запись на сессию, пропуск на месте, не тот день, «не найден» / не одобрен,
// другой город, ошибка сети. Тогда плашка получает «Сканировать дальше». Запасной путь на этом же экране — поиск по фамилии
// (D-11/D-12: телефон делегата сел, а сеть есть), кнопка «Отметить» шлёт ту же отметку через
// /checkin/manual (свой попап не открывает — закрывать нечего). Счётчик прихода вверху —
// /checkin/stats (задача A2: построчно по городам, когда сервер отдаёт `cities`, иначе один
// общий счётчик).
//
// Точки (D-18): «Вход» + сессии СЕГОДНЯ (/checkin/points) — «идёт сейчас» первыми, каждая с
// собственным счётчиком отмеченных (+ вместимость зала, если задана). Менеджер без
// закреплённого города видит селектор города (сервер отдаёт `cities`) — точки сессий грузятся
// заново при выборе.
//
// Защита от повторного скана: камера в непрерывном режиме присылает ОДИН И ТОТ ЖЕ текст QR
// много раз за секунды, пока волонтёр не отвёл камеру — `scan_gate.js` глушит повторы того же
// текста, а QR следующего делегата, пойманный во время отправки, ставит в очередь (не
// выбрасывает). Занятость снимается сразу по ответу на скан; счётчики грузятся без ожидания.
//
// Регистрация на месте (D-41, 27.09) — только при включённом тумблере города стойки
// (`onsite_enabled` из /checkin/points, D-36): на 🔴 «не одобрен / прошлый сезон» — кнопка
// «Пропустить и одобрить» (всегда через подтверждение с именем, один человек за запрос), на
// отклонённой менеджером — только «Пропустить вопреки отказу» со своим подтверждением, на
// «не найден» и пустом поиске — QR короткой анкеты (data URI в JSON: тег img не шлёт initData),
// список «Ждут на стойке» — walk-in сегодняшнего дня своего города. Подписи — /checkin/net-texts.

import { atUsername, flatRow, errorText, isCoreHandledError, noticeBox } from "../ui.js";
import { haptic } from "../motion.js";
import { createNetHealth, timed } from "../net_health.js";
import { createScanGate, HOLD } from "../scan_gate.js";
import { enrollButton, offersEnroll } from "../scanner_enroll.js";
import { scanContinues } from "../scanner_flow.js";

const ENTRY_POINT = "entry";
const SHOP_POINT = "shop";
const TRAINING_POINT = "training"; // «🧪 Тренировка» ничего не пишет — кнопок «на месте» там нет
const SHOP_FAIL_TEXT = "Не удалось свериться со списком точек. Стойка магазина недоступна — выдачу отметить нельзя.";
const SHOP_MANUAL_TEXT = "Поиск и отметка по фамилии здесь недоступны без права отметок. Найдите делегата в чате с ботом: /shop.";
const SHOP_UNAVAILABLE_TEXT = "Стойка магазина сейчас недоступна. Откройте чат с ботом: /shop.";
// QR и отметка по фамилии на точке shop: ответ неясен — не просим сканировать сразу ещё раз.
const SHOP_CHECK_CHAT_TEXT = "Ответ стойки не получен. Проверьте в чате с ботом, появилась ли карточка делегата, прежде чем сканировать повторно.";

// #/scanner/shop берёт решение сервера (`shop`), а не общий список входа и сессий.
// Готовая стойка — только точка shop. Иначе причина и следующий шаг, без отметки входа.
export function shopStand(data) {
  const shop = data && data.shop;
  const point = shop && shop.point;
  if (shop && shop.available === true && point && point.point === SHOP_POINT) {
    return { ready: true, point, text: "", nextHash: null };
  }
  if (shop && typeof shop.reason === "string" && shop.reason) {
    const next = typeof shop.next === "string" ? shop.next.trim() : "";
    return {
      ready: false,
      point: null,
      text: next ? `${shop.reason} ${next}` : shop.reason,
      nextHash: shop.next_hash === "#/scanner" ? "#/scanner" : null,
    };
  }
  const points = data && Array.isArray(data.points) ? data.points : [];
  const found = points.find((pt) => pt && pt.point === SHOP_POINT);
  if (found) return { ready: true, point: found, text: "", nextHash: null };
  return { ready: false, point: null, text: SHOP_UNAVAILABLE_TEXT, nextHash: null };
}

// 403 раздела или права приходит без текста стойки. Сеть и прочие отказы — null,
// экран оставляет общую фразу про список точек.
export function shopRefusal(err) {
  const reason = err && err.payload ? err.payload.reason : "";
  if (reason === "section_off") {
    return {
      text: "Раздел «🎫 Сканер» выключен. Включите его или откройте чат с ботом: /shop.",
      nextHash: null,
    };
  }
  if (reason === "no_cap") {
    return {
      text: "Нет права магазина: нужна роль «🎮 Менеджер геймификации». Выдачу ищите в чате с ботом: /shop.",
      nextHash: null,
    };
  }
  return null;
}
const SEARCH_DEBOUNCE_MS = 300;
const COUNTERS_DEBOUNCE_MS = 800;

const NETWORK_TEXT = "Нет связи — переходите на приложение-сканер.";
// Скан и отметка ждут ответа не дольше SCAN_TIMEOUT_MS: на «подвисшем» Wi-Fi площадки fetch
// висит минутами, а сканер всё это время не принимал бы новые QR.
const SCAN_TIMEOUT_MS = 7000;
const TIMEOUT_TEXT = "Нет ответа от сервера — отсканируйте ещё раз (если отметка всё же прошла, покажет «Уже был»). Повторяется — переходите на приложение-сканер.";
const NO_SCANNER_TEXT = "Камера недоступна.";
const SEARCH_OFFLINE_TEXT = "Нет связи. Подключитесь к интернету, чтобы найти делегата.";
const MARK_OFFLINE_TEXT = "Нет связи. Отметка не отправлена. После подключения нажмите «Отметить».";
const MARK_UNKNOWN_TEXT = "Ответ не получен. Проверьте связь и нажмите «Отметить» ещё раз. Если отметка сохранилась, появится «Уже был».";
const SCAN_UNKNOWN_TEXT = "Ответ не получен. Проверьте связь и отсканируйте этот пропуск ещё раз. Если отметка сохранилась, появится «Уже был».";

const STATUS_TONE = {
  new: "success",
  moved: "success",
  duplicate: "warn",
  denied: "error",
  not_found: "error",
  foreign_event: "error",
  wrong_city: "error",
  invalid_point: "error",
  onsite_off: "error",
  rejected: "error",
  undone: "warn",
  // «🛍 Магазин»: делегат найден, карточка ушла в чат. Не зелёная — на входе её не принять за «пропущен».
  shop: "warn",
  undo_refused: "error",
  // вход не в день форума делегата: ничего не записано, волонтёру — проверить (проба накануне,
  // делегат другого города у стойки без привязки)
  not_forum_day: "warn",
};
const STATUS_HEADING = {
  new: "Отмечен",
  error: "Отметка не подтверждена",
  denied: "Не пропущен",
  not_found: "Не пропущен",
  foreign_event: "Не пропущен",
  wrong_city: "Не пропущен",
  invalid_point: "Не пропущен",
  onsite_off: "Не пропущен",
  rejected: "Не пропущен",
  not_forum_day: "Не отмечен",
  shop: "🛍 Магазин — вход НЕ отмечен",
};
// Запасные подписи регистрации на месте — только если /checkin/net-texts не дошёл.
const ONSITE_FALLBACK = {
  onsite_approve_button_text: "✅ Пропустить и одобрить",
  onsite_approve_confirm_text: "Одобрить {name} на месте и отметить вход? Решение запишется на вас.",
  onsite_register_button_text: "📝 Зарегистрировать на месте",
  onsite_pending_title_text: "📝 Ждут на стойке",
  onsite_override_button_text: "⚠️ Пропустить вопреки отказу",
  onsite_remove_button_text: "🗑 Убрать",
  onsite_remove_confirm_text: "Убрать {name} из списка ждущих? Короткая анкета удалится — если человек всё же придёт, ему нужно будет заполнить её заново.",
  onsite_move_confirm_text: "Человек записан в другом городе — после одобрения он переедет в {city}.",
  onsite_override_confirm_text: "Заявку {name} отклонил менеджер. Пропустить вопреки отказу и отметить вход? Отказ будет отменён, решение запишется на вас и попадёт в журнал.",
};
const HAPTIC_BY_TONE = { success: "success", warn: "warning", error: "error" };

// Сеть не ответила (fetch упал до HTTP-статуса) — ApiError всегда несёт число в `.status`,
// «сырой» TypeError браузера — нет; тот же приём различения, что нужен только этому экрану
// (остальные экраны молча используют общий screenText("network_error") без развилки).
function isNetworkError(err) {
  return !(err && typeof err.status === "number");
}

function markFailureText(point, err) {
  if (point === SHOP_POINT && (isNetworkError(err) || err.timeout || err.status >= 500)) {
    return SHOP_CHECK_CHAT_TEXT;
  }
  if (isNetworkError(err) || err.status >= 500) return SCAN_UNKNOWN_TEXT;
  return errorText(err, "Не удалось отправить отметку. Попробуйте ещё раз.");
}

function failureText(err, fallback) {
  if (err && err.timeout) return TIMEOUT_TEXT;
  return isNetworkError(err) ? NETWORK_TEXT : errorText(err, fallback);
}

function timeOnly(stamp) {
  if (!stamp) return "";
  const text = String(stamp);
  const spaceIdx = text.indexOf(" ");
  return (spaceIdx >= 0 ? text.slice(spaceIdx + 1) : text).slice(0, 5);
}

// Подписка на закрытие попапа камеры снимается при уходе с экрана (как в form.js).
let tgRef = null;
let popupClosedHandler = null;
let disposeScanner = null;

export function unmount() {
  disposeScanner?.();
  disposeScanner = null;
  if (tgRef && popupClosedHandler && typeof tgRef.offEvent === "function") {
    tgRef.offEvent("scanQrPopupClosed", popupClosedHandler);
  }
  tgRef = null;
  popupClosedHandler = null;
}

export async function render(root, params, ctx) {
  const { h, api, navigate } = ctx;
  // #/scanner/shop держит точку shop на скан и ручную отметку. Общий #/scanner этот флаг не ставит.
  const shopOnly = Boolean(params && params.point === SHOP_POINT);
  // Поиск и ручная отметка ходят в /checkin/search и /checkin/manual — там нужна капа checkin.
  // Менеджеру только с moderate_game эти кнопки отвечают 403, поэтому их нет, а есть /shop.
  const caps = ctx.me && Array.isArray(ctx.me.caps) ? ctx.me.caps : [];
  const showManual = caps.includes("checkin") && ctx.me.sections?.checkin !== false;
  const manualInitiallyOpen = showManual && params?.point === "manual";
  let active = true;
  const offline = () => navigator.onLine === false;

  const { el: notice, say } = noticeBox(h);
  const statsBox = h("div", { class: "checkin-stats" }, h("span", { class: "muted", text: "Загрузка…" }));
  const plaque = h("div", { class: "checkin-plaque hidden" });
  const scanBtn = h("button", { class: "btn", type: "button", text: "📷 Сканировать" });
  const searchInput = h("input", {
    class: "input", id: "scanner-surname", type: "search", autocomplete: "off", spellcheck: "false",
    "aria-describedby": "scanner-search-help",
  });
  const searchStatus = h("p", { class: "muted", role: "status", "aria-atomic": "true" });
  const searchRetry = h("button", { class: "btn secondary hidden", type: "button", text: "Повторить поиск" });
  const searchResults = h("div", { class: "flat-list" });
  const scanReceipt = h("div", {}, plaque);
  const manualReceipt = h("div");
  const manualToggle = h("button", {
    class: "btn secondary", type: "button", text: "Найти по фамилии",
    "aria-expanded": String(manualInitiallyOpen), "aria-controls": "scanner-manual",
  });
  const manualPanel = h("div", { id: "scanner-manual", hidden: !manualInitiallyOpen },
    h("div", { class: "field" }, h("label", { for: "scanner-surname", text: "Фамилия делегата" }), searchInput),
    h("p", { id: "scanner-search-help", class: "muted", text: "Введите хотя бы две буквы. Для поиска нужен интернет." }),
    searchStatus,
    searchRetry,
    manualReceipt,
    searchResults,
  );
  const fallbackNote = h("p", { class: "muted hidden", text: NO_SCANNER_TEXT });
  const citySelect = h("select", { class: "input", id: "scanner-city" });
  const cityField = h("div", { class: "field hidden" }, h("label", { for: "scanner-city", text: "Город" }), citySelect);
  const pointChips = h("div", { class: "flat-list" }, h("span", { class: "muted", text: "Загрузка…" }));
  const pointCounter = h("div", { class: "muted checkin-point-counter" });
  for (const node of [manualPanel, pointChips, statsBox, plaque]) {
    node.style.overflowWrap = "anywhere";
  }

  // Идея №11: полоса «сеть медленная». Тексты — с сервера (/checkin/net-texts, в переводе),
  // берутся при открытии экрана; если тогда не дошли — дозапрашиваются после первой удачной
  // отметки. Решение «показать/скрыть» — net_health.js по времени ответа скана/отметки.
  const netText = h("span", { class: "checkin-net-banner-text", text: "⚠️" });
  const netHelp = h("div", { class: "checkin-net-banner-help hidden" });
  const netHelpBtn = h("button", { class: "btn secondary checkin-net-banner-how hidden", type: "button" });
  netHelpBtn.addEventListener("click", () => netHelp.classList.toggle("hidden"));
  const netBanner = h("div", { class: "checkin-net-banner hidden", role: "status" },
    h("div", { class: "checkin-net-banner-row" }, netText, netHelpBtn),
    netHelp,
  );
  netBanner.style.overflowWrap = "anywhere";
  const netHealth = createNetHealth();
  let netTextsCity = null;
  let onsiteTexts = {};

  async function loadNetTexts() {
    // Подписи полосы и «на месте» — капа checkin. На стойке магазина они не нужны.
    const city = cityParam();
    if (shopOnly || netTextsCity === city) return;
    try {
      const t = await api(city ? `/checkin/net-texts?city=${city}` : "/checkin/net-texts");
      if (!active || !actions.isConnected || city !== cityParam()) return;
      netTextsCity = city;
      onsiteTexts = t.onsite || {};
      applyOnsite();
      if (t.text) netText.textContent = `⚠️ ${t.text}`;
      if (t.help_label && t.help_text) {
        netHelpBtn.textContent = t.help_label;
        netHelp.textContent = t.help_text;
        netHelpBtn.classList.remove("hidden");
      }
    } catch (err) {
      // сеть уже плохая — полоса останется с одним значком, тексты дозапросим позже
    }
  }

  function onNetChange(degraded) {
    netBanner.classList.toggle("hidden", !degraded);
    if (!degraded) netHelp.classList.add("hidden");
  }

  function measured(fn) {
    return timed(netHealth, fn, onNetChange);
  }

  // ── регистрация на месте (D-41): подписи, блок «Ждут на стойке» ─────────────────────────
  let onsiteEnabled = false;
  let onsiteCanApprove = false; // право «Одобрять на месте» (onsite_can_approve из /points)
  let onsiteBusy = false;

  function ot(key) {
    return onsiteTexts[key] || ONSITE_FALLBACK[key] || "";
  }

  const rosterToggle = h("summary", { text: ONSITE_FALLBACK.onsite_pending_title_text });
  const onsiteList = h("div", { class: "flat-list" });
  const onsiteRegBtn = h("button", { class: "btn secondary", type: "button", onClick: () => showWalkinQr() });
  const onsiteRefresh = h("button", {
    class: "btn secondary", type: "button", text: "🔄 Обновить", onClick: () => loadOnsitePending(),
  });
  const onsiteSearch = h("input", { class: "input", type: "text", placeholder: "Фамилия в списке" });
  const onsiteCount = h("div", { class: "muted" });
  const onsiteMore = h("button", {
    class: "btn secondary hidden", type: "button", text: "Показать ещё", onClick: () => loadOnsitePending(true),
  });
  let onsiteSearchTimer = null;
  onsiteSearch.addEventListener("input", () => {
    if (onsiteSearchTimer) clearTimeout(onsiteSearchTimer);
    onsiteSearchTimer = setTimeout(() => loadOnsitePending(), SEARCH_DEBOUNCE_MS);
  });
  const onsiteRoster = h("details", { hidden: true },
    rosterToggle,
    h("div", { class: "field" }, onsiteSearch),
    h("div", { class: "task-actions" }, onsiteRefresh),
    onsiteCount,
    onsiteList,
    h("div", { class: "task-actions" }, onsiteMore),
  );
  onsiteRoster.style.overflowWrap = "anywhere";
  rosterToggle.style.minHeight = "var(--tap-min)";
  const onsiteRegistration = h("div", { class: "task-actions hidden" }, onsiteRegBtn);
  onsiteRegBtn.style.overflowWrap = "anywhere";
  onsiteRoster.addEventListener("toggle", () => {
    if (onsiteRoster.open) loadOnsitePending();
    else {
      onsiteSearch.value = "";
      onsiteList.replaceChildren();
      onsiteCount.textContent = "";
    }
  });

  function applyOnsite() {
    onsiteRoster.hidden = !onsiteEnabled;
    onsiteRegistration.classList.toggle("hidden", !onsiteEnabled);
    if (!onsiteEnabled) onsiteRoster.open = false;
    onsiteRegBtn.textContent = ot("onsite_register_button_text");
    rosterToggle.textContent = ot("onsite_pending_title_text");
  }

  function onsiteAllowed() {
    return !shopOnly && onsiteEnabled && selectedPoint !== TRAINING_POINT;
  }

  function cityParam() {
    return encodeURIComponent(citySelect.value || "");
  }

  if (shopOnly || !showManual) statsBox.classList.add("hidden");
  const queueStatus = h("p", { class: "muted", role: "status" });
  const actions = h("div", { class: "task-actions" }, scanBtn, showManual ? manualToggle : null);
  root.append(
    h("h1", { class: "plate-title", text: shopOnly ? "Стойка магазина" : "Сканер" }),
    netBanner,
    statsBox,
    notice,
    cityField,
    h("div", { class: "field" },
      h("label", { text: "Точка" }),
      pointChips,
      pointCounter,
    ),
    actions,
    fallbackNote,
    !showManual && shopOnly ? h("p", { class: "muted", text: SHOP_MANUAL_TEXT }) : null,
    queueStatus,
    scanReceipt,
    showManual ? manualPanel : null,
    onsiteRegistration,
    onsiteRoster,
  );

  async function loadStats() {
    if (shopOnly || !showManual || !active) return;
    let stats;
    try {
      stats = await api("/checkin/stats");
    } catch (err) {
      if (!active || isCoreHandledError(err)) return;
      statsBox.replaceChildren(h("span", {
        class: "muted", text: isNetworkError(err) ? NETWORK_TEXT : "Счётчик недоступен.",
      }));
      return;
    }
    if (!active) return;
    if (stats.cities) {
      const rows = stats.cities.map((c) => h("div", { text: `${c.label}: пришли ${c.arrived} из ${c.approved}` }));
      // «Итого» — только когда городов больше одного (один город итог лишь повторяет).
      if (rows.length > 1) rows.push(h("div", { class: "checkin-stats-total", text: `Итого: ${stats.arrived} из ${stats.approved}` }));
      rows.unshift(h("div", { text: stats.today ? "Сегодня:" : "За форум:" }));
      statsBox.replaceChildren(...rows);
    } else {
      const head = stats.today ? "Сегодня пришли" : "Пришли за форум";
      statsBox.replaceChildren(h("span", { text: `${head}: ${stats.arrived} из ${stats.approved} одобренных` }));
    }
  }

  // ── точки отметки (D-18): «Вход» + сессии СЕГОДНЯ, «идёт сейчас» первыми ────────────────
  // На #/scanner/shop выбранная точка всегда shop: вход, сессия и тренировка сюда не подставляются.
  let selectedPoint = shopOnly ? SHOP_POINT : ENTRY_POINT;
  let pointsData = [];
  let shopReady = !shopOnly;
  let contextVersion = 0;
  let pointsVersion = 0;

  function renderPointCounter() {
    const current = pointsData.find((pt) => pt.point === selectedPoint);
    if (!current) { pointCounter.textContent = ""; return; }
    // Бэклог чек-ина №7: у «🧪 Тренировка» счётчика нет — вместо него пометка с сервера.
    if (current.count == null) { pointCounter.textContent = current.note || ""; return; }
    const countText = current.capacity ? `${current.count} из ${current.capacity}` : String(current.count);
    pointCounter.textContent = `Отмечено на точке: ${countText}`;
  }

  function renderPointChips() {
    if (pointsData.length === 0) {
      pointChips.replaceChildren(h("span", { class: "muted", text: "Точки недоступны." }));
      return;
    }
    const chips = pointsData.map((pt) => {
      const isSel = pt.point === selectedPoint;
      const countText = pt.count == null ? ""
        : ` · ${pt.capacity ? `${pt.count} из ${pt.capacity}` : String(pt.count)}`;
      // Текстом, не 🔴: красный кружок новички читали как ошибку (приёмка 13.10).
      const liveText = pt.live ? " · идёт сейчас" : "";
      return h("button", {
        class: `chip-choice${isSel ? " chosen" : ""}`, type: "button",
        text: `${pt.label}${countText}${liveText}`,
        "aria-pressed": String(isSel),
        onClick: () => {
          if (isSel) return;
          selectedPoint = pt.point;
          changeContext();
          renderPointChips();
        },
      });
    });
    pointChips.replaceChildren(...chips);
    renderPointCounter();
  }

  function blockShop(text, nextHash) {
    if (shopReady) changeContext();
    shopReady = false;
    pointsData = [];
    onsiteEnabled = false;
    onsiteCanApprove = false;
    applyOnsite();
    scanBtn.setAttribute("disabled", "");
    const nodes = [h("span", { class: "muted", text })];
    if (nextHash === "#/scanner") {
      nodes.push(h("button", {
        class: "btn secondary", type: "button", text: "Открыть сканер входа",
        onClick: () => navigate("#/scanner"),
      }));
    }
    pointChips.replaceChildren(...nodes);
    pointCounter.textContent = "";
    say(text, "warn");
  }

  function applyPointCities(data) {
    if (data.cities) {
      cityField.classList.remove("hidden");
      citySelect.replaceChildren(
        h("option", { value: "", text: "Выберите город" }),
        ...data.cities.map((c) => h("option", { value: c.code, text: c.label })),
      );
      if (data.city) citySelect.value = data.city;
    } else if (!data.city || data.city !== citySelect.value) {
      cityField.classList.add("hidden");
      citySelect.value = "";
    }
  }

  async function loadPoints(cityCode) {
    if (!active || !actions.isConnected) return;
    const request = ++pointsVersion;
    let data;
    try {
      data = await api(cityCode
        ? `/checkin/points?city=${encodeURIComponent(cityCode)}`
        : "/checkin/points", { timeoutMs: SCAN_TIMEOUT_MS, quiet: shopOnly });
    } catch (err) {
      if (!active || request !== pointsVersion) return;
      if (shopOnly) {
        const refusal = shopRefusal(err);
        blockShop(refusal ? refusal.text : SHOP_FAIL_TEXT, refusal && refusal.nextHash);
        return;
      }
      // Уже показанные точки не стираем: после паузы обновление могло не дойти,
      // а волонтёр всё ещё сканирует вчерашний выбор — его поправит следующий удачный ответ.
      if (pointsData.length) return;
      pointChips.replaceChildren(h("span", {
        class: "muted", text: isNetworkError(err) ? NETWORK_TEXT : "Точки недоступны.",
      }));
      return;
    }
    if (!active || request !== pointsVersion) return;
    const previous = [selectedPoint, citySelect.value, onsiteEnabled, onsiteCanApprove];
    applyPointCities(data);
    let points = Array.isArray(data.points) ? data.points : [];
    if (shopOnly) {
      const stand = shopStand(data);
      if (!stand.ready) {
        blockShop(stand.text, stand.nextHash);
        return;
      }
      selectedPoint = SHOP_POINT;
      shopReady = true;
      pointsData = [stand.point];
      if (canScan) scanBtn.removeAttribute("disabled");
      renderPointChips();
      onsiteEnabled = false;
      onsiteCanApprove = false;
      applyOnsite();
      return;
    }
    pointsData = points;
    // Входа в списке может не быть: менеджер геймификации видит только магазин.
    if (!pointsData.some((pt) => pt.point === selectedPoint)) {
      selectedPoint = pointsData.some((pt) => pt.point === ENTRY_POINT)
        ? ENTRY_POINT
        : (pointsData[0] ? pointsData[0].point : ENTRY_POINT);
    }
    renderPointChips();
    onsiteEnabled = showManual && Boolean(data.onsite_enabled);
    onsiteCanApprove = Boolean(data.onsite_can_approve);
    const current = [selectedPoint, citySelect.value, onsiteEnabled, onsiteCanApprove];
    if (previous.some((value, i) => value !== current[i])) {
      changeContext();
    }
    applyOnsite();
  }

  citySelect.addEventListener("change", async () => {
    selectedPoint = ENTRY_POINT;
    pointsData = [];
    renderPointChips();
    renderPointCounter();
    changeContext();
    netTextsCity = null;
    onsiteTexts = {};
    onsiteEnabled = false;
    onsiteCanApprove = false;
    applyOnsite();
    loadNetTexts();
    await loadPoints(citySelect.value || undefined);
    await loadOnsitePending();
  });

  const SCAN_POPUP_TEXT = "Зелёная — отмечен. Жёлтая — уже был. Окно закроется, только если надо что-то нажать.";

  // Попап камеры открыт: при 🟢 он остаётся поверх плашки — кнопку «↩️ Отменить» под ним не
  // видно, поэтому её отсчёт стартует, когда попап закрыт.
  let popupOpen = false;
  let starting = false;

  // После паузы в сканере остаётся вчерашняя сессия. Первый QR уходит в неё и краснеет
  // («не сегодня»), список обновляется уже после отказа, и повтор того же человека проходит.
  // Поэтому точки перечитываем до открытия камеры.
  async function startScan() {
    if (!canScan || starting || manualInFlight || !active) return;
    if (offline()) {
      queueStatus.textContent = "Нет связи. Подключитесь к интернету и продолжите сканирование.";
      return;
    }
    starting = true;
    try {
      await loadPoints(citySelect.value || undefined);
      if (!active || !actions.isConnected || (shopOnly && !shopReady)) return;
      scanReceipt.append(plaque);
      popupOpen = true;
      const gate = scanGate;
      tg.showScanQrPopup({ text: SCAN_POPUP_TEXT }, (text) => active && gate === scanGate ? scanGateCallback(text) : false);
      scanGate.resume();
      noteQueued();
    } catch (err) {
      popupOpen = false;
      fallbackNote.textContent = showManual ? `${NO_SCANNER_TEXT} Нажмите «Найти по фамилии».` : NO_SCANNER_TEXT;
      fallbackNote.classList.remove("hidden");
    } finally {
      starting = false;
    }
  }

  function onVisibilityChange() {
    if (document.visibilityState === "visible") loadPoints(citySelect.value || undefined);
  }
  document.addEventListener("visibilitychange", onVisibilityChange);

  // closeButton=true — не-🟢 исход (duplicate/denied/not_found/foreign_event/другой город
  // форума/сетевая ошибка) или 🟢 с кнопкой записи на сессию: родной попап уже закрыт (submitScan вызвал tg.closeScanQrPopup()
  // до этого показа), плашка получает крупную кнопку «Сканировать дальше», заново открывающую
  // попап.
  // Идея №32: «↩️ Отменить» — только у своей только что поставленной отметки (сервер отдаёт
  // `res.undo` лишь для new/moved), кнопка живёт `undo.seconds` секунд. Таймер — удобство, не
  // защита: окно, «своя» и «последняя» проверяются на сервере (/checkin/undo).
  let undoTimer = null;
  let pendingUndo = null; // кнопка, отрисованная под открытым попапом: { btn, seconds, acceptUntil }

  function startUndoCountdown(btn, seconds) {
    if (undoTimer) clearTimeout(undoTimer);
    undoTimer = setTimeout(() => { btn.remove(); undoTimer = null; }, (seconds || 10) * 1000);
  }

  function onScanPopupClosed() {
    popupOpen = false;
    noteQueued();
    if (!pendingUndo) return;
    const { btn, seconds, acceptUntil } = pendingUndo;
    pendingUndo = null;
    if (!btn.isConnected) return;
    if (Date.now() >= acceptUntil) { btn.remove(); return; } // сервер уже не примет
    startUndoCountdown(btn, seconds);
    if (typeof plaque.scrollIntoView === "function") plaque.scrollIntoView({ block: "center" });
  }

  function undoButton(undo, scanResult) {
    const city = citySelect.value || undefined;
    const btn = h("button", { class: "btn secondary checkin-plaque-undo", type: "button", text: undo.label });
    btn.addEventListener("click", async () => {
      if (btn.hasAttribute("disabled")) return;
      btn.setAttribute("disabled", "");
      if (undoTimer) { clearTimeout(undoTimer); undoTimer = null; }
      pendingUndo = null;
      // Тренировка: отметки нет — показываем, как выглядит отмена, без запроса на сервер.
      if (undo.demo) {
        showPlaque({
          status: "undone", reason_text: undo.text, full_name: scanResult.full_name, city: scanResult.city, city_label: scanResult.city_label,
          training_note: scanResult.training_note,
        }, { closeButton: true });
        return;
      }
      let res;
      try {
        res = await api("/checkin/undo", { method: "POST", body: { id: undo.id, city } });
      } catch (err) {
        res = { status: "error", reason_text: isNetworkError(err) ? NETWORK_TEXT : errorText(err, "Не получилось отменить.") };
      }
      showPlaque(res, { closeButton: true });
      await loadStats();
      await loadPoints(citySelect.value || undefined);
    });
    if (popupOpen && popupClosedHandler) { // старый клиент без события закрытия — отсчёт сразу
      const acceptMs = (undo.valid_seconds || undo.seconds || 10) * 1000;
      pendingUndo = { btn, seconds: undo.seconds, acceptUntil: Date.now() + acceptMs };
    } else {
      startUndoCountdown(btn, undo.seconds);
    }
    return btn;
  }

  function showPlaque(res, { closeButton = false } = {}) {
    if (undoTimer) { clearTimeout(undoTimer); undoTimer = null; }
    pendingUndo = null;
    const tone = STATUS_TONE[res.status] || "error";
    plaque.className = `checkin-plaque tone-${tone}`;
    const dot = tone === "success" ? "🟢" : tone === "warn" ? "🟡" : "🔴";
    const heading = res.status === "undone" || res.status === "undo_refused"
      ? res.reason_text
      : res.status === "duplicate"
      ? (res.scanned_at ? `Уже был в ${timeOnly(res.scanned_at)}` : "Уже был")
      : res.status === "moved"
      ? `Перенесено${res.previous_title ? ` с «${res.previous_title}»` : ""}`
      : (STATUS_HEADING[res.status] || "Не пропущен");
    const nextBtn = h("button", { class: "btn checkin-plaque-next", type: "button", text: "📷 Сканировать дальше" });
    nextBtn.addEventListener("click", () => {
      plaque.classList.add("hidden");
      startScan();
    });
    plaque.replaceChildren(...[
      h("div", { class: "checkin-plaque-dot", text: dot }),
      h("div", { class: "checkin-plaque-heading", role: "status", text: heading }),
      res.full_name ? h("div", { class: "checkin-plaque-name", text: res.full_name }) : null,
      res.city_label
        ? h("div", { class: res.city_emphasis ? "checkin-plaque-city checkin-plaque-city-big" : "checkin-plaque-city", text: res.city_label })
        : null,
      res.reason_text && heading !== res.reason_text
        ? h("div", { class: "checkin-plaque-reason", text: res.reason_text }) : null,
      res.hint ? h("div", { class: "checkin-plaque-reason", text: res.hint }) : null,
      res.training_note ? h("div", { class: "checkin-plaque-city", text: `🧪 ${res.training_note}` }) : null,
      res.undo ? undoButton(res.undo, res) : null,
      !shopOnly && res.onsite_approve && res.telegram_id && selectedPoint !== TRAINING_POINT
        ? onsiteApproveButton({ telegram_id: res.telegram_id, full_name: res.full_name, onsite_move_to: res.onsite_move_to }) : null,
      !shopOnly && res.onsite_override && res.telegram_id && selectedPoint !== TRAINING_POINT
        ? onsiteApproveButton({ telegram_id: res.telegram_id, full_name: res.full_name }, { override: true }) : null,
      !shopOnly && res.onsite_register && selectedPoint !== TRAINING_POINT ? onsiteRegisterButton() : null,
      !shopOnly && res.day_override && res.telegram_id && selectedPoint !== TRAINING_POINT ? dayOverrideButton(res) : null,
      !shopOnly && offersEnroll(res, { training: selectedPoint === TRAINING_POINT })
        ? enrollButton(res, { h, api, say, failureText, refreshCounters, timeoutMs: SCAN_TIMEOUT_MS }) : null,
      closeButton ? nextBtn : null,
    ].filter(Boolean));
    haptic(HAPTIC_BY_TONE[tone] || "error");
  }

  // Пока ждём ответа на скан (на медленном Wi-Fi — до нескольких секунд), на экране «проверяю»,
  // а не плашка предыдущего человека: волонтёр не примет чужой результат за этот.
  function showChecking(text = "Проверяю…") {
    if (undoTimer) { clearTimeout(undoTimer); undoTimer = null; }
    pendingUndo = null;
    plaque.className = "checkin-plaque";
    plaque.replaceChildren(
      h("div", { class: "checkin-plaque-dot", text: "⏳" }),
      h("div", { class: "checkin-plaque-heading", role: "status", text }),
    );
  }

  // Дата форума в настройках неверна — менеджер отмечает «всё равно» (сервер проверяет право).
  function dayOverrideButton(res) {
    const btn = h("button", { class: "btn secondary", type: "button", text: "⚠️ Отметить всё равно" });
    btn.addEventListener("click", async () => {
      if (btn.hasAttribute("disabled")) return;
      const ok = await askConfirm(`Отметить вход ${res.full_name || "делегата"}, хотя по настройкам у делегата сегодня нет форума? Если дата форума указана неверно — поправьте её в админке.`);
      if (!ok) return;
      btn.setAttribute("disabled", "");
      try {
        const out = await api("/checkin/manual", {
          method: "POST", timeoutMs: SCAN_TIMEOUT_MS,
          body: { telegram_id: res.telegram_id, point: selectedPoint, city: citySelect.value || undefined, force_day: true },
        });
        showPlaque(out, { closeButton: true });
        refreshCounters();
      } catch (err) {
        btn.removeAttribute("disabled");
        say(failureText(err, "Не получилось отметить — попробуйте ещё раз."), "warn");
      }
    });
    return btn;
  }

  function closeScanPopup() {
    popupOpen = false;
    if (tg && typeof tg.closeScanQrPopup === "function") tg.closeScanQrPopup();
  }

  // Счётчики (шапка, чипы точек) — фоном и с дебаунсом: серия сканов даёт одну пару запросов,
  // а очередной скан не ждёт их ответа (иначе QR следующего делегата терялся).
  let countersTimer = null;
  function refreshCounters() {
    if (countersTimer) clearTimeout(countersTimer);
    countersTimer = setTimeout(() => {
      countersTimer = null;
      if (active && actions.isConnected) {
        loadStats();
        loadPoints(citySelect.value || undefined);
      }
    }, COUNTERS_DEBOUNCE_MS);
  }

  // Под плашкой отказа: QR, пойманные во время отправки, ждут «Сканировать дальше».
  function noteQueued() {
    const n = scanGate.pending().length;
    const next = scanGate.isHeld() || !popupOpen ? "Нажмите «Сканировать», чтобы отправить их." : "Ждут отправки.";
    queueStatus.textContent = n ? `QR в очереди: ${n}. ${next}` : "";
  }

  // Завершается по ответу на сам скан — следующий QR из очереди уходит сразу. Не-🟢 исход
  // возвращает HOLD: очередь ждёт явного «Сканировать дальше», плашку отказа не затирает.
  // 🟢 с предложением записи на сессию держится так же: кнопку «Записать / Перезаписать на эту»
  // под открытой камерой не видно, а следующий скан затёр бы плашку.
  function postScan(payloadText) {
    return measured(() => api("/checkin/scan", {
      method: "POST", timeoutMs: SCAN_TIMEOUT_MS,
      body: { payload: payloadText, point: selectedPoint, city: citySelect.value || undefined },
    }));
  }

  async function submitScan(payloadText) {
    const version = contextVersion;
    if (!active) return HOLD;
    if (shopOnly && !shopReady) {
      closeScanPopup();
      showPlaque({ status: "error", reason_text: SHOP_FAIL_TEXT }, { closeButton: true });
      return HOLD;
    }
    scanReceipt.append(plaque);
    showChecking();
    try {
      let res;
      try {
        res = await postScan(payloadText);
      } catch (err) {
        // После паузы первый запрос часто не доходит (радио телефона ещё спит).
        // Повтор один: отметка идемпотентна, второй ответ «уже был» — не вторая запись.
        if (!active || version !== contextVersion) return HOLD;
        if (selectedPoint === SHOP_POINT || !isNetworkError(err)) throw err;
        res = await postScan(payloadText);
      }
      if (!active || version !== contextVersion) return HOLD;
      loadNetTexts();
      const holds = !scanContinues(res, {
        training: selectedPoint === TRAINING_POINT,
        offersEnroll,
      });
      if (holds) closeScanPopup(); // 🟡/🔴/кнопка записи — попап закрывается, плашка даёт «дальше»
      showPlaque(res, { closeButton: holds });
      refreshCounters();
      if (!holds) {
        noteQueued();
        return undefined;
      }
    } catch (err) {
      if (!active || version !== contextVersion || isCoreHandledError(err)) return HOLD;
      closeScanPopup(); // сетевая ошибка, таймаут, любая другая — тоже 🔴, попап закрывается
      const text = markFailureText(selectedPoint, err);
      showPlaque({ status: "error", reason_text: text }, { closeButton: true });
    }
    noteQueued();
    return HOLD;
  }

  // ── скан QR: непрерывный режим ────────────────────────────────────────────────────────
  // Синхронный колбэк не знает исход — попап закрывает submitScan() сам (возвращаем false).
  let scanGate = createScanGate({ submit: submitScan });
  const scanGateCallback = (text) => {
    const result = scanGate.onText(text);
    noteQueued();
    return result;
  };

  const tg = window.Telegram && window.Telegram.WebApp;
  const canScan = Boolean(tg && typeof tg.showScanQrPopup === "function");
  if (!canScan) {
    scanBtn.setAttribute("disabled", "");
    if (showManual) manualToggle.classList.remove("secondary");
    fallbackNote.className = "muted";
  }
  scanBtn.addEventListener("click", startScan);
  if (tg && typeof tg.onEvent === "function") {
    tg.onEvent("scanQrPopupClosed", onScanPopupClosed);
    popupClosedHandler = onScanPopupClosed;
    tgRef = tg;
  }

  // ── поиск по фамилии (D-11/D-12) ──────────────────────────────────────────────────────
  let searchTimer = null;
  let searchVersion = 0;
  let manualInFlight = false;

  function clearSearch() {
    ++searchVersion;
    clearTimeout(searchTimer);
    searchResults.replaceChildren();
    searchRetry.classList.add("hidden");
    searchStatus.textContent = "";
  }

  function changeContext() {
    ++contextVersion;
    if (scanGate.pending().length) {
      queueStatus.textContent = "Точка или город изменились. QR из очереди нужно отсканировать заново.";
    }
    if (popupOpen) closeScanPopup();
    scanGate = createScanGate({ submit: submitScan });
    plaque.classList.add("hidden");
    plaque.replaceChildren();
    onsiteList.replaceChildren();
    clearSearch();
    if (!manualPanel.hidden && searchInput.value.trim().length >= 2) {
      searchStatus.textContent = "Повторите поиск для текущей точки и города.";
      searchRetry.classList.remove("hidden");
    }
  }

  manualToggle.addEventListener("click", () => {
    // У старых клиентов событие закрытия камеры может не прийти.
    if (popupOpen) onScanPopupClosed();
    manualPanel.hidden = !manualPanel.hidden;
    manualToggle.setAttribute("aria-expanded", String(!manualPanel.hidden));
    if (!manualPanel.hidden) {
      searchInput.focus();
      return;
    }
    searchInput.value = "";
    clearSearch();
    if (plaque.parentElement === manualReceipt) {
      plaque.classList.add("hidden");
      plaque.replaceChildren();
    }
  });

  function personRow(person, meta, action) {
    return h("div", { class: "flat-row" }, h("div", { class: "flat-row-body" },
      h("div", { class: "program-session-title", text: person.full_name }),
      h("div", { class: "muted", text: meta }),
      action ? h("div", { class: "task-actions" }, action) : null,
    ));
  }

  function resultRow(person) {
    const metaBase = [person.city_label, atUsername(person.username), person.university]
      .filter(Boolean).join(" · ") || "—";
    const meta = person.eligible ? metaBase : `${metaBase} — ${person.reason_text || "не допущен"}`;
    if (!person.eligible && person.onsite_approve && onsiteAllowed()) {
      return personRow(person, meta, onsiteApproveButton(person));
    }
    if (!person.eligible && person.onsite_override && onsiteAllowed()) {
      return personRow(person, meta, onsiteApproveButton(person, { override: true }));
    }
    if (person.onsite_register && onsiteAllowed()) {
      return personRow(person, meta, onsiteRegisterButton());
    }
    if (!person.eligible) return personRow(person, meta);
    const btn = h("button", { class: "btn secondary", type: "button", text: "Отметить" });
    if (shopOnly && !shopReady) btn.setAttribute("disabled", "");
    const version = contextVersion;
    const query = searchVersion;
    btn.addEventListener("click", async () => {
      if (!active || btn.disabled || manualInFlight || starting || scanGate.isBusy()
        || version !== contextVersion || query !== searchVersion) return;
      if (popupOpen) onScanPopupClosed();
      if (shopOnly && !shopReady) {
        say(SHOP_FAIL_TEXT, "warn");
        return;
      }
      manualReceipt.append(plaque);
      if (offline()) {
        showManualReceipt({ status: "error", reason_text: MARK_OFFLINE_TEXT });
        return;
      }
      manualInFlight = true;
      searchInput.disabled = true;
      btn.setAttribute("disabled", "");
      showManualReceipt(null);
      try {
        const res = await measured(() => api("/checkin/manual", {
          method: "POST", timeoutMs: SCAN_TIMEOUT_MS, body: { telegram_id: person.telegram_id, point: selectedPoint, city: citySelect.value || undefined },
        }));
        if (!active) return;
        loadNetTexts();
        if (version === contextVersion && !manualPanel.hidden && query === searchVersion) showManualReceipt(res);
        refreshCounters();
      } catch (err) {
        if (!active || version !== contextVersion || manualPanel.hidden || query !== searchVersion || isCoreHandledError(err)) return;
        const unknown = isNetworkError(err) || err.status >= 500;
        const reason = unknown ? (selectedPoint === SHOP_POINT ? SHOP_CHECK_CHAT_TEXT : MARK_UNKNOWN_TEXT)
          : errorText(err, "Не удалось отправить отметку. Нажмите «Отметить» ещё раз.");
        showManualReceipt({ status: "error", reason_text: reason });
      } finally {
        manualInFlight = false;
        searchInput.disabled = false;
        if (shopOnly && !shopReady) btn.setAttribute("disabled", "");
        else btn.removeAttribute("disabled");
      }
    });
    return personRow(person, meta, btn);
  }

  function showManualReceipt(res) {
    if (!res) {
      showChecking("Отправляем отметку…");
    } else {
      showPlaque(res);
    }
    plaque.scrollIntoView({ block: "nearest" });
  }

  async function search(q, request) {
    if (!active || !showManual || manualPanel.hidden) return;
    const needle = q.trim();
    if (needle.length < 2) return;
    if (shopOnly && !shopReady) {
      searchStatus.textContent = SHOP_FAIL_TEXT;
      return;
    }
    if (offline()) {
      searchStatus.textContent = SEARCH_OFFLINE_TEXT;
      searchRetry.classList.remove("hidden");
      return;
    }
    searchStatus.textContent = "Ищем делегата…";
    let items;
    try {
      const page = await api(`/checkin/search?q=${encodeURIComponent(needle)}&city=${cityParam()}`, { timeoutMs: SCAN_TIMEOUT_MS });
      items = page.items;
    } catch (err) {
      if (!active || request !== searchVersion || isCoreHandledError(err)) return;
      searchStatus.textContent = offline() ? SEARCH_OFFLINE_TEXT
        : "Поиск недоступен. Проверьте связь и нажмите «Повторить поиск».";
      searchRetry.classList.remove("hidden");
      return;
    }
    if (!active || request !== searchVersion) return;
    if (items.length === 0) {
      searchStatus.textContent = "Никого не нашли. Проверьте написание фамилии.";
      if (onsiteAllowed()) searchResults.append(h("div", { class: "task-actions" }, onsiteRegisterButton()));
      return;
    }
    searchStatus.textContent = `Найдено: ${items.length}.`;
    searchResults.append(...items.map(resultRow));
  }

  searchInput.addEventListener("input", () => {
    clearSearch();
    if (plaque.parentElement === manualReceipt) {
      plaque.classList.add("hidden");
      plaque.replaceChildren();
    }
    const value = searchInput.value;
    const request = searchVersion;
    searchTimer = setTimeout(() => search(value, request), SEARCH_DEBOUNCE_MS);
  });
  searchRetry.addEventListener("click", () => {
    clearSearch();
    search(searchInput.value, searchVersion);
  });

  // ── регистрация на месте (D-41) ──────────────────────────────────────────────────────
  function askConfirm(text) {
    return new Promise((resolve) => {
      if (tg && typeof tg.showConfirm === "function") {
        try {
          tg.showConfirm(text, (ok) => resolve(Boolean(ok)));
          return;
        } catch (err) {
          // старый клиент Telegram — ниже обычный confirm
        }
      }
      resolve(window.confirm(text));
    });
  }

  // Одобрение ОДНОГО человека у стойки: всегда через подтверждение с именем, кнопка
  // заблокирована на время запроса (двойной тап). Решение и отметку пишет сервер.
  // override — заявку отклонил менеджер: своё подтверждение («отказ будет отменён») и флаг
  // override_reject, без него сервер отклонённую заявку не одобряет.
  async function approveOnsite(person, btn, override = false) {
    if (onsiteBusy) return;
    const confirmKey = override ? "onsite_override_confirm_text" : "onsite_approve_confirm_text";
    let question = ot(confirmKey).replace("{name}", person.full_name || "—");
    // walk-in «не того» города: одобрение переведёт его в город стойки — говорим это прямо.
    if (person.onsite_move_to) question += `\n\n${ot("onsite_move_confirm_text").replace("{city}", person.onsite_move_to)}`;
    const ok = await askConfirm(question);
    if (!ok) return;
    onsiteBusy = true;
    if (btn) btn.setAttribute("disabled", "");
    try {
      const res = await measured(() => api("/checkin/onsite/approve", {
        method: "POST",
        body: { telegram_id: person.telegram_id, city: citySelect.value || undefined, override_reject: override },
      }));
      showPlaque(res, { closeButton: true });
      await loadStats();
      await loadPoints(citySelect.value || undefined);
      await loadOnsitePending();
    } catch (err) {
      say(isNetworkError(err) ? NETWORK_TEXT : errorText(err, "Не получилось одобрить — попробуйте ещё раз."), "warn");
    } finally {
      onsiteBusy = false;
      if (btn) btn.removeAttribute("disabled");
    }
  }

  function onsiteApproveButton(person, { override = false } = {}) {
    const label = ot(override ? "onsite_override_button_text" : "onsite_approve_button_text");
    const btn = h("button", { class: override ? "btn secondary" : "btn", type: "button", text: label });
    btn.addEventListener("click", () => {
      if (btn.hasAttribute("disabled")) return;
      approveOnsite(person, btn, override);
    });
    return btn;
  }

  function onsiteRegisterButton() {
    return h("button", {
      class: "btn secondary", type: "button", text: ot("onsite_register_button_text"),
      onClick: () => showWalkinQr(),
    });
  }

  // QR короткой анкеты своего города — для камеры телефона человека. Картинка приходит
  // data URI внутри JSON: отдельный URL картинки получил бы 401 (тег img не шлёт initData).
  async function showWalkinQr() {
    let res;
    try {
      res = await measured(() => api(`/checkin/onsite/link?city=${cityParam()}`));
    } catch (err) {
      say(isNetworkError(err) ? NETWORK_TEXT : errorText(err, "Не получилось показать QR — попробуйте ещё раз."), "warn");
      return;
    }
    if (!res.url || !res.qr) {
      say(res.reason_text || "Не получилось показать QR — попробуйте ещё раз.", "warn");
      return;
    }
    if (undoTimer) { clearTimeout(undoTimer); undoTimer = null; }
    if (manualPanel.hidden) scanReceipt.append(plaque);
    const closeBtn = h("button", {
      class: "btn secondary checkin-plaque-next", type: "button", text: "Закрыть",
      onClick: () => plaque.classList.add("hidden"),
    });
    plaque.className = "checkin-plaque checkin-onsite-qr";
    plaque.replaceChildren(...[
      h("div", { class: "checkin-plaque-heading", text: ot("onsite_register_button_text") }),
      h("img", { class: "checkin-onsite-qr-img", src: res.qr, alt: "QR" }),
      h("div", { class: "checkin-plaque-city checkin-onsite-qr-url", text: res.url }),
      res.hint ? h("div", { class: "checkin-plaque-reason", text: res.hint }) : null,
      closeBtn,
    ].filter(Boolean));
    if (typeof plaque.scrollIntoView === "function") plaque.scrollIntoView({ block: "center" });
  }

  // «Ждут на стойке»: при открытии экрана, после смены города и после каждого одобрения —
  // без таймера-опроса (сеть на площадке слабая), плюс кнопка «Обновить».
  // Постранично (сервер отдаёт total/next_offset) и с поиском по фамилии: при сотнях коротких
  // анкет у стойки старые не пропадают молча. append=true — «Показать ещё» дописывает страницу.
  let onsiteOffset = 0;

  function onsiteRow(it, canApprove) {
    const actions = canApprove
      ? h("div", { class: "task-actions" }, it.reason_text ? null : onsiteApproveButton(it), onsiteRemoveButton(it))
      : null;
    return flatRow(h, {
      title: it.full_name,
      meta: [it.university, atUsername(it.username), it.registered_at, it.reason_text].filter(Boolean).join(" · ") || "—",
      trailing: actions,
    });
  }

  async function loadOnsitePending(append = false) {
    if (!active || !onsiteEnabled || !onsiteRoster.open) return;
    const version = contextVersion;
    const offset = append ? onsiteOffset : 0;
    const q = encodeURIComponent(onsiteSearch.value.trim());
    let page;
    try {
      page = await api(`/checkin/onsite/pending?city=${cityParam()}&q=${q}&offset=${offset}`);
    } catch (err) {
      if (!active || version !== contextVersion || !onsiteRoster.open || isCoreHandledError(err)) return;
      onsiteList.replaceChildren(h("p", {
        class: "error-inline",
        text: isNetworkError(err) ? NETWORK_TEXT : "Список недоступен — нажмите «Обновить».",
      }));
      return;
    }
    if (!active || version !== contextVersion || !onsiteRoster.open) return;
    const items = page.items || [];
    const canApprove = Boolean(page.can_approve);
    onsiteOffset = page.next_offset || 0;
    onsiteMore.classList.toggle("hidden", page.next_offset == null);
    onsiteCount.textContent = page.total ? `Всего: ${page.total}` : "";
    if (!append && items.length === 0) {
      onsiteList.replaceChildren(h("p", { class: "muted", text: onsiteSearch.value.trim() ? "Никого не нашли" : "Пока никого" }));
      return;
    }
    const rows = items.map((it) => onsiteRow(it, canApprove));
    if (append) onsiteList.append(...rows);
    else onsiteList.replaceChildren(...rows);
  }

  // «Убрать» короткую анкету (случайная, дубль, человек ушёл): подтверждение с именем, строку
  // удаляет сервер (только walk-in без решения своего города).
  async function removeWalkin(person, btn) {
    if (onsiteBusy) return;
    const ok = await askConfirm(ot("onsite_remove_confirm_text").replace("{name}", person.full_name || "—"));
    if (!ok) return;
    onsiteBusy = true;
    if (btn) btn.setAttribute("disabled", "");
    try {
      const res = await measured(() => api("/checkin/onsite/remove", {
        method: "POST", body: { telegram_id: person.telegram_id, city: citySelect.value || undefined },
      }));
      if (res.status !== "removed") say(res.reason_text || "Убрать не получилось.", "warn");
      await loadOnsitePending();
    } catch (err) {
      say(isNetworkError(err) ? NETWORK_TEXT : errorText(err, "Не получилось убрать — попробуйте ещё раз."), "warn");
    } finally {
      onsiteBusy = false;
      if (btn) btn.removeAttribute("disabled");
    }
  }

  function onsiteRemoveButton(person) {
    const btn = h("button", { class: "btn secondary", type: "button", text: ot("onsite_remove_button_text") });
    btn.addEventListener("click", () => {
      if (btn.hasAttribute("disabled")) return;
      removeWalkin(person, btn);
    });
    return btn;
  }

  disposeScanner = () => {
    active = false;
    document.removeEventListener("visibilitychange", onVisibilityChange);
    clearTimeout(searchTimer);
    clearTimeout(onsiteSearchTimer);
    clearTimeout(countersTimer);
    clearTimeout(undoTimer);
    if (popupOpen) closeScanPopup();
  };
  if (showManual) loadNetTexts();
  await loadStats();
  await loadPoints();
}
