// Ядро Mini App: bootstrap Telegram WebApp SDK, hash-роутер по таблице ROUTES, навигация
// по правам и экраны состояний. Экраны приложения живут в screens/*.js и подгружаются
// лениво; каждый модуль экспортирует render(root, params, ctx) и НИЧЕГО не правит здесь.
//
// Контракт экранного модуля:
//   export async function render(root, params, ctx)
//     root   — элемент #screen (уже очищен);
//     params — параметры маршрута ({ id } и т.п.);
//     ctx    — { me, tg, h, esc, api, setMainButton, navigate, showState }.
//   Необязательно: export function unmount() — при уходе с экрана.
//
// Весь текст из БД/реестра в DOM идёт через textContent (помощник h()) — innerHTML с
// интерполяцией запрещён (сторожевой тест, T-19-07).

import { initHeader } from "./header.js";
import { api, ApiError, esc, postInteraction, setAuthErrorHandler } from "./api.js";
import { controlOf, createVisit, screenOf } from "./interaction.js";
import { icon } from "./icons.js";
import { applyMotionTier, slideIn } from "./motion.js";
import { applyServerTexts, bindSectionLabels, chromeText, setFileToken, labelText } from "./ui.js";

initHeader();

const tg = window.Telegram && window.Telegram.WebApp;
const root = document.documentElement;
const body = document.body;
const ds = body.dataset;
const screenEl = document.getElementById("screen");
const navEl = document.getElementById("nav");

// Quick 260915-4mw (ANIM-01/02): направление перехода между экранами — "fwd" по умолчанию,
// "back" ставится ТОЛЬКО backToHistory() (Telegram BackButton — основной путь «назад» в
// WebView) непосредственно перед history.back(). route() снимает флаг в локальную константу
// в самом начале и сразу возвращает "fwd", чтобы ни одна ветка выхода (missing/error/showState)
// не оставляла залипшее «назад» следующему обычному переходу вперёд.
let navDirection = "fwd";

// Раскладка навигации менеджера (D-10, голосование команды не закрыто): "tabbar" (A, нижний
// таб-бар) / "toptabs" (B, верхние табы) / "hub" (C, счётчики на плитках). Правится ОДНА эта
// строка — все три раскладки уже свёрстаны в app.css (body[data-nav="…"]), смена варианта
// после голосования не требует правки ни одного экрана.
const NAV_LAYOUT = "hub";
body.dataset.nav = NAV_LAYOUT;

// ── таблица маршрутов (один в один с планом фазы; {id} — параметр) ──────────────────────
export const ROUTES = [
  ["#/hub", "screens/hub.js"],
  ["#/desk/{topic}", "screens/workspace.js"],
  ["#/tasks", "screens/tasks.js"],
  ["#/task/{id}", "screens/card.js"],
  ["#/profile", "screens/profile.js"],
  ["#/coins", "screens/coins.js"],
  ["#/leaderboard", "screens/leaderboard.js"],
  ["#/submit/{id}", "screens/submit.js"],
  ["#/review", "screens/review.js"],
  ["#/stats", "screens/stats.js"],
  ["#/admin-tasks", "screens/admin_tasks.js"],
  // Найдено планом 19.1-08 (визуальная сверка): отдельная литеральная запись «#/task-edit/new»
  // стояла ПЕРЕД «#/task-edit/{id}» и перехватывала маршрут первой — params.id оставался
  // undefined (у литерального паттерна нет {id}), а task_edit.js::isNew сравнивает именно со
  // строкой "new" -> сравнение всегда ложно, мастер создания реально уходил в renderEdit(undefined)
  // и падал на /admin/tasks/undefined (422). "new" и так проходит [^/]+ у {id} — вторая запись
  // не нужна, params.id === "new" срабатывает сама.
  ["#/task-edit/{id}", "screens/task_edit.js"],
  ["#/admin-coins", "screens/admin_coins.js"],
  ["#/settings", "screens/settings.js"],
  // Phase 22 Plan 07 (D-16): страница одного раздела настроек — тот же модуль settings.js
  // (params.code решает, что рисовать), не отдельный screens/*-файл и не строка NAV (плитка
  // раздела строит hash сама, settings.js::SECTION_ICONS).
  ["#/settings/{code}", "screens/settings.js"],
  // Квик 260915-skg (P5): результат поиска настроек открывает саму настройку, не начало
  // раздела — settings.js::render читает params.key и подсвечивает строку.
  ["#/settings/{code}/{key}", "screens/settings.js"],
  ["#/form", "screens/form.js"],
  ["#/applications", "screens/applications.js"],
  ["#/questions", "screens/questions.js"],
  // Quick 260906-8uq (FAQ-05): делегатский экран «❓ Частые вопросы».
  ["#/faq", "screens/faq.js"],
  // D-29: делегатский экран «📅 Программа» (таблица из программы бота или фото).
  ["#/program", "screens/program.js"],
  ["#/contacts", "screens/contacts.js"],
  // Quick 260906-nxp: менеджерский экран ведения того же списка (список/правка/порядок/
  // город/удаление) — тот же раздел «faq», второй записи чекбокса не заводится.
  ["#/admin-faq", "screens/admin_faq.js"],
  // Редактор правил автоотказа. Отдельной записи «#/admin-reject-rule/new» нет:
  // "new" и так попадает в {id}, как у «#/task-edit/{id}» выше.
  ["#/admin-reject-rules", "screens/admin_reject_rules.js"],
  ["#/admin-reject-rule/{id}", "screens/admin_reject_rule.js"],
  // Phase 30 (30-05, задача 3, A2-07): полноэкранный статус заявки (на проверке / одобрена /
  // отклонена) — под тумблером `reg_form_status_screen`; выключен -> hub.js на этот hash не
  // ведёт вовсе (плита остаётся некликабельной, сегодняшнее поведение).
  ["#/status", "screens/status.js"],
  // Квик 260915-4mu: мастер первой настройки события — доступ по праву `settings`
  // (проверяет сервер на каждом запросе), не строка NAV: плитка хаба строится вне NAV,
  // как dashboardTile (hub.js::renderManagerHub).
  ["#/setup", "screens/setup.js"],
  // Phase 12 (FORUM-CHECKIN.md, D-08): сканер отметки на форуме.
  // Стойка магазина — тот же экран с точкой в hash (#/scanner/shop). Общий сканер без точки остаётся.
  ["#/scanner", "screens/scanner.js"],
  ["#/scanner/{point}", "screens/scanner.js"],
  // Указатель рассылки, SOS и находок — один модуль, тема в hash.
  ["#/chat/{topic}", "screens/chat_pointer.js"],
  // Папка входов дня форума — не конструктор сценариев.
  ["#/forum-day", "screens/forum_day.js"],
  ["#/reserve", "screens/reserve.js"],
  ["#/nudge", "screens/nudge.js"],
  ["#/letter", "screens/letter.js"],
  ["#/training-move", "screens/training_move.js"],
  ["#/lift-reject", "screens/lift_reject.js"],
  // Папка «Баллы» и стойки магазина — витрины здесь нет.
  ["#/coins-shop", "screens/coins_shop.js"],
  // Цифры регистраций — не статистика геймы #/stats.
  ["#/figures", "screens/reg_figures.js"],
  // Три числа отметок площадки.
  ["#/arrivals", "screens/arrivals.js"],
  // Таблица регистраций и три слота форм. Вкладки и книга отсюда не меняются.
  ["#/sheets-forms", "screens/sheets_forms.js"],
  // Магазин баллов: делегатский экран «🛍 Магазин» (витрина, «Взять», мои брони).
  ["#/shop", "screens/shop.js"],
  // Разметка сертификата. В чате этого экрана нет.
  ["#/certificate-markup", "screens/certificate_markup.js"],
  // Рамки на картинке макета QR. Файл по-прежнему грузится в боте.
  ["#/qr-card-layout", "screens/qr_card_layout.js"],
];

// Разделы админки (Phase 20, ADMIN-IA-04, D-05): те же восемь разделов и ровно те же подписи,
// что менеджер видит в корне `/admin`. ИСТОЧНИК ПРАВДЫ — `handlers/admin_sections.py::SECTIONS`;
// расхождение подписи или порядка роняет тест `test_section_groups_match_bot_sections`, а не
// всплывает у менеджера двумя разными картами админки.
// Список пар, а не объект: порядок разделов на экране — контракт (путь делегата), а порядок
// ключей объекта в JS контрактом не является.
// Подписи ВКЛАДОК этим списком НЕ подменяются — они по-прежнему приходят из реестра
// (`miniapp_section_*`) через `body.dataset.sectionLabels`, см. hub.js::sectionLabelsFromDom.
export const SECTION_GROUPS = [
  ["event", "🎪 Событие"],
  ["form", "📝 Анкета"],
  ["apps", "📋 Заявки"],
  ["pay", "💳 Оплата"],
  ["comms", "📢 Общение"],
  ["game", "🎮 Геймификация"],
  ["amb", "🤝 Амбассадоры"],
  ["data", "📊 Данные"],
  ["manage", "🔧 Управление"],
];

// Навигация: вкладка показывается, если раздел включён чекбоксом (miniapp_section_*) И
// человек имеет к нему доступ: делегатские — при is_delegate, менеджерские — по caps.
// `group` — раздел из SECTION_GROUPS, под заголовком которого плитка встаёт в хабе менеджера
// (hub.js). У делегатских записей его нет: делегатский хаб не группируется (D-05). Поле лишнее
// для visibleNav/homeHash/navLabel и раскладок A/B — они его игнорируют.
export const NAV = [
  { hash: "#/tasks", section: "tasks", delegate: true },
  { hash: "#/coins", section: "coins", delegate: true },
  { hash: "#/leaderboard", section: "leaderboard", delegate: true },
  // Магазин баллов: вычисляемый раздел без чекбокса — `me.sections.shop` сервер считает сам
  // (витрина открыта, на ней есть товары, монеты делегату доступны; miniapp/routers/shop.py).
  { hash: "#/shop", section: "shop", delegate: true },
  { hash: "#/profile", section: "profile", delegate: true },
  { hash: "#/form", section: "form", delegate: true },
  // Quick 260906-8uq (FAQ-05): делегатский раздел — рядом с form (визуальный хаб строится
  // из visibleNav() сам, второй правки экрана хаба не требуется).
  { hash: "#/faq", section: "faq", delegate: true },
  // D-29: «📅 Программа» — раздел без своего чекбокса, `me.sections.program` вычисляет сервер
  // тем же гейтом, что кнопку программы в чате (miniapp/routers/program.py).
  { hash: "#/program", section: "program", delegate: true },
  { hash: "#/contacts", section: "contacts", delegate: true },
  { hash: "#/applications", section: "applications", cap: "moderate_reg", group: "apps" },
  { hash: "#/questions", section: "questions", cap: "moderate_reg", group: "apps" },
  // Quick 260906-nxp: менеджерское ведение FAQ — сразу после #/questions (менеджерские
  // разделы идут вместе); section "faq" — тот же чекбокс, что у делегатского #/faq выше
  // (пара «делегатский раздел + менеджерский экран того же домена под одним чекбоксом» уже
  // есть в проекте, #/coins и #/admin-coins); staffOnly НЕ ставим — менеджер, зарегистрированный
  // делегатом, обязан сохранить доступ к ведению FAQ.
  { hash: "#/admin-faq", section: "faq", cap: "moderate_reg", group: "apps" },
  // Правила автоотказа — тот же раздел «📋 Заявки», без своего чекбокса: видимость
  // решает уже существующий раздел settings и право settings.
  { hash: "#/admin-reject-rules", section: "settings", cap: "settings", group: "apps", label: "🚫 Правила автоотказа" },
  { hash: "#/review", section: "review", cap: "moderate_game", group: "game" },
  { hash: "#/admin-tasks", section: "admin_tasks", cap: "moderate_game", group: "game" },
  { hash: "#/admin-coins", section: "coins", cap: "moderate_game", staffOnly: true, group: "game" },
  // Экран — статистика ГЕЙМЫ: маршрут /stats/game требует ещё и moderate_game (alsoCap).
  // Без него плитка вела бы в «Нет доступа» — у менеджера заявок без геймы её нет.
  { hash: "#/stats", section: "stats", cap: "stats", alsoCap: "moderate_game", group: "data" },
  { hash: "#/settings", section: "settings", cap: "settings", group: "manage" },
  // Phase 12 (FORUM-CHECKIN.md, D-08): сканер отметки на форуме — первый пункт группы
  // «🎪 Событие». anyCap: плитку видит и менеджер геймификации (магазин без отметок входа).
  { hash: "#/scanner", section: "checkin", cap: "checkin", anyCap: ["checkin", "moderate_game"], group: "event" },
];

// Иконки навигации (D-13) по маршруту — общий словарь для таб-бара (раскладка A) и плиток
// хаба (screens/hub.js), чтобы иконка раздела не расходилась между раскладками.
export const NAV_ICONS = {
  "#/tasks": "target",
  "#/coins": "coins",
  "#/leaderboard": "trophy",
  "#/profile": "user",
  "#/form": "file-text",
  "#/faq": "help-circle",
  "#/program": "calendar",
  "#/contacts": "phone-outgoing",
  "#/shop": "wallet",
  "#/applications": "shield-check",
  "#/questions": "message-circle",
  "#/admin-faq": "help-circle",
  "#/admin-reject-rules": "ban",
  "#/review": "check-circle-2",
  "#/admin-tasks": "clipboard-list",
  "#/admin-coins": "wallet",
  "#/stats": "bar-chart-2",
  "#/settings": "settings",
  // Phase 12 (FORUM-CHECKIN.md, D-08): переиспользуем существующую "camera" (Phase 23.1) —
  // сканер QR визуально ближе всего к камере из уже запертого инвентаря
  // (tests/test_web_assets_260823.py::EXPECTED_ICON_NAMES), новой геометрии не заводим.
  "#/scanner": "camera",
};

const compiled = ROUTES.map(([pattern, module]) => {
  const names = [];
  const source = pattern
    .slice(1)
    .replace(/[.*+?^$()|[\]\\]/g, "\\$&")
    .replace(/\{(\w+)\}/g, (_, name) => {
      names.push(name);
      return "([^/]+)";
    });
  return { regex: new RegExp(`^${source}$`), module, names };
});

// ── DOM-помощник: h(tag, attrs, ...children) — текст только через textContent ────────────
export function h(tag, attrs, ...children) {
  const el = document.createElement(tag);
  if (attrs) {
    for (const [key, value] of Object.entries(attrs)) {
      if (value == null || value === false) continue;
      if (key === "class") el.className = value;
      else if (key === "text") el.textContent = value;
      else if (key.startsWith("on") && typeof value === "function") {
        el.addEventListener(key.slice(2).toLowerCase(), value);
      } else el.setAttribute(key, value === true ? "" : String(value));
    }
  }
  for (const child of children.flat()) {
    if (child == null || child === false) continue;
    el.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return el;
}

function clear(el) {
  el.replaceChildren();
}

// ── Telegram SDK bootstrap ───────────────────────────────────────────────────────────────
function applySafeArea() {
  if (!tg) return;
  const inset = tg.contentSafeAreaInset || {};
  const safe = tg.safeAreaInset || {};
  root.style.setProperty("--tg-safe-top", `${(inset.top || 0) + (safe.top || 0)}px`);
  root.style.setProperty("--tg-safe-bottom", `${(inset.bottom || 0) + (safe.bottom || 0)}px`);
}

// Phase 30 (30-05, задача 4, A2-08): личный override темы поверх `tg.colorScheme` — поповер
// настроек в шапке анкеты (`screens/form.js`), клиентский флаг, в БД не пишется (30-UI-SPEC.md
// § «Настройки в шапке анкеты», решение оркестратора 12.09: «меняет только эту анкету у тебя»
// на уровне ЭФФЕКТА — сама тема технически меняет всё приложение до сброса, потому что токены
// оформления висят на `:root`, второй набор токенов только для анкеты не заводим).
const THEME_OVERRIDE_KEY = "aiesec_miniapp_theme_override_v1"; // "auto" | "dark" | "light"

export function themeOverride() {
  try {
    const v = localStorage.getItem(THEME_OVERRIDE_KEY);
    return v === "dark" || v === "light" ? v : "auto";
  } catch (_) {
    return "auto";
  }
}

export function setThemeOverride(value) {
  try {
    if (value === "auto") localStorage.removeItem(THEME_OVERRIDE_KEY);
    else localStorage.setItem(THEME_OVERRIDE_KEY, value);
  } catch (_) { /* приватный режим/недоступный localStorage — override просто не сохранится */ }
  applyTheme();
}

export function applyTheme() {
  const override = themeOverride();
  const auto = override === "auto";
  const dark = override === "dark" || (auto && tg && tg.colorScheme === "dark");
  if (dark) {
    root.dataset.theme = "dark";
    // Только bg/text из themeParams (D-02); остальные токены — из :root[data-theme="dark"].
    // Реальные themeParams Telegram подставляются ТОЛЬКО когда тема реально авто (совпадает с
    // Telegram) — принудительный override рисует чистую тёмную тему токенов, не смешивает с
    // цветами клиента Telegram, под который override как раз обходит.
    if (auto && tg) {
      const params = tg.themeParams || {};
      if (params.bg_color) root.style.setProperty("--bg", params.bg_color);
      if (params.text_color) root.style.setProperty("--text", params.text_color);
      return;
    }
    root.style.removeProperty("--bg");
    root.style.removeProperty("--text");
  } else {
    delete root.dataset.theme;
    root.style.removeProperty("--bg");
    root.style.removeProperty("--text");
  }
}

function backToHistory() {
  navDirection = "back";
  history.back();
}

function bootstrapTelegram() {
  applyMotionTier(); // до первой отрисовки (D-17); работает и без tg (браузерный fallback D-05)
  if (!tg) return;
  try {
    tg.ready();
    tg.expand();
    if (typeof tg.disableVerticalSwipes === "function") tg.disableVerticalSwipes();
  } catch (_) { /* старый клиент без части методов — не критично */ }
  applyTheme();
  applySafeArea();
  if (tg.onEvent) {
    tg.onEvent("themeChanged", applyTheme);
    tg.onEvent("contentSafeAreaChanged", applySafeArea);
    tg.onEvent("safeAreaChanged", applySafeArea);
  }
  if (tg.BackButton) tg.BackButton.onClick(backToHistory);
}

// ── MainButton: принадлежит текущему экрану ─────────────────────────────────────────────
let mainButtonHandler = null;

function setMainButton(text, onClick, options = {}) {
  if (!tg || !tg.MainButton) return;
  const button = tg.MainButton;
  if (mainButtonHandler) button.offClick(mainButtonHandler);
  mainButtonHandler = null;
  if (!text || !onClick) {
    button.hide();
    return;
  }
  mainButtonHandler = onClick;
  button.setText(text);
  button.onClick(onClick);
  if (options.disabled) button.disable(); else button.enable();
  button.show();
}

function updateBackButton(hash) {
  if (!tg || !tg.BackButton) return;
  const isHome = !hash || hash === "#/" || hash === homeHash();
  if (isHome) tg.BackButton.hide(); else tg.BackButton.show();
}

// Лист поверх экрана забирает BackButton себе и обязан вернуть историю. Telegram зовёт
// каждый зарегистрированный обработчик, поэтому один onClick поверх backToHistory уводил
// бы и лист, и предыдущий экран.
export function suspendBackButton(handler) {
  if (!tg || !tg.BackButton || typeof handler !== "function") return () => {};
  tg.BackButton.offClick(backToHistory);
  tg.BackButton.onClick(handler);
  tg.BackButton.show();
  return () => {
    tg.BackButton.offClick(handler);
    tg.BackButton.onClick(backToHistory);
    updateBackButton(location.hash);
  };
}

// ── экраны состояний ─────────────────────────────────────────────────────────────────────
// D-13 (найдено планом 19.1-08 при визуальной сверке): эмодзи здесь были функциональной
// UI-иконкой, не голосом текста реестра ("эмодзи только в текстах реестра") -- заменены на
// линейные SVG из icons.js, тем же приёмом, что таб-бар/плитки хаба (NAV_ICONS). Копия
// STATE_TITLES/текстов НЕ переписана — UI-SPEC явно оставляет её вне этой фазы, в отличие от
// визуального рестайла самой карточки `.state`, который в границах.
const STATE_ICONS = { "open-in-bot": "link", expired: "clock", "no-access": "x", disabled: "alert-triangle", missing: "alert-triangle" };
const STATE_TITLES = {
  "open-in-bot": "Откройте через бота",
  expired: "Сессия истекла",
  "no-access": "Нет доступа",
  disabled: "Приложение выключено",
  missing: "Раздел пока недоступен",
};
const STATE_CHROME = {
  "open-in-bot": "state_open_in_bot",
  expired: "state_expired",
  "no-access": "state_no_access",
  disabled: "state_disabled",
  missing: "state_missing",
};

let terminal = false; // после терминального экрана роутер больше не рисует экраны

// Три причины 403, которые раньше схлопывались в общий «Нет доступа» или в код вида
// "(unregistered)". Текст — следующее действие. Технический код остаётся в data-diag.
const DENIAL_NEXT = {
  unregistered: "Сначала пройдите регистрацию в боте",
  section_off: "Организаторы пока не открыли программу",
  no_cap: "Раздел доступен сотрудникам с соответствующим правом",
};

export function denialPresentation(payload) {
  const body = payload && typeof payload === "object" ? payload : {};
  const reason = typeof body.reason === "string" ? body.reason : "";
  const kind = typeof body.kind === "string" ? body.kind : "";
  const section = typeof body.section === "string" ? body.section : "";
  const cap = typeof body.cap === "string" ? body.cap : "";
  const token = (value) => (/^[a-z0-9_]{1,40}$/.test(value) ? value : "");
  const extra = token(kind) || token(section) || token(cap);
  const diag = [token(reason), extra].filter(Boolean).join(":");
  let text = "";
  if (reason === "delegate_gate" && kind === "unregistered") text = DENIAL_NEXT.unregistered;
  else if (reason === "section_off") text = DENIAL_NEXT.section_off;
  else if (reason === "no_cap") text = DENIAL_NEXT.no_cap;
  else if (typeof body.text === "string" && body.text && !/^\([^)]*\)$/.test(body.text)) text = body.text;
  return { text, diag, primary: Object.values(DENIAL_NEXT).includes(text) };
}

export function showState(state, detail, diag) {
  setMainButton(null);
  clear(navEl);
  const card = h("section", { class: "state", "data-state": state },
    h("div", { class: "icon" }, icon(STATE_ICONS[state] || "alert-triangle")),
    h("h1", { text: chromeText(STATE_CHROME[state] || "", STATE_TITLES[state] || "") }),
  );
  // Код ответа API (reason, kind, section, cap) — диагностика, не подпись. ПД сюда не пишется.
  if (typeof diag === "string" && /^[a-z0-9_:-]{1,80}$/.test(diag)) {
    card.setAttribute("data-diag", diag);
  }

  if (state === "open-in-bot") {
    card.append(h("p", { text: ds.openInBotText }));
    const actions = h("div", { class: "actions" });
    if (ds.deepLink) {
      actions.append(h("a", { class: "btn", href: ds.deepLink, text: chromeText("open_in_telegram", "Открыть в Телеграме") }));
    }
    // Запасной вход менеджера (D-05): Login Widget дашборда. Показывается всегда — браузер
    // не знает, кто перед ним. Адрес относительный и не берётся из данных (T-19-75).
    // /auth/callback вернёт на корень дашборда (/), а не в /app — об этом подсказка.
    actions.append(h("a", { class: "btn secondary", href: "/login", text: ds.loginButton }));
    card.append(actions);
    card.append(h("p", { class: "hint", text: ds.loginHint }));
    terminal = true;
  } else if (state === "expired") {
    card.append(h("p", { text: ds.sessionExpiredText }));
    if (tg) {
      card.append(h("div", { class: "actions" },
        h("button", { class: "btn", type: "button", text: chromeText("close", "Закрыть"), onClick: () => tg.close() }),
      ));
    }
    terminal = true;
  } else if (state === "no-access") {
    const primary = typeof detail === "string" && Object.values(DENIAL_NEXT).includes(detail);
    const denialKey = detail === DENIAL_NEXT.unregistered
      ? "denial_unregistered"
      : detail === DENIAL_NEXT.section_off
        ? "denial_section_off"
        : "denial_no_cap";
    card.append(h("p", { text: primary ? chromeText(denialKey, detail) : ds.noAccessText }));
    if (!primary && detail) card.append(h("p", { class: "faint", text: detail }));
    card.append(h("div", { class: "actions" },
      h("a", { class: "btn ghost", href: homeHash(), text: chromeText("home", "На главную") }),
    ));
  } else if (state === "disabled") {
    card.append(h("p", { text: ds.disabledText }));
    terminal = true;
  } else if (state === "missing") {
    card.append(h("p", { text: chromeText("missing_body", "Этот экран ещё не подключён. Всё то же самое есть в боте.") }));
    card.append(h("div", { class: "actions" },
      h("a", { class: "btn ghost", href: homeHash(), text: chromeText("home", "На главную") }),
    ));
  }

  clear(screenEl);
  screenEl.append(card);
}

// Квик 260923-en2: решение владельца 23.09 «закрой разделы до новой анкеты» — делегат
// прошлого сезона получает 403 delegate_gate {kind: "past_season"} на всех делегатских
// ручках. Кодовое имя kind человеку не показываем (CLAUDE.md «бот для людей») — вместо
// общей ветки no-access с "(past_season)" рисуем отдельный экран с человеческим текстом
// возвращенца (те же реестровые ключи start_text_returning/start_returning_cta_text, что
// уже отдаёт /app/api/hub/status делегату этого же вида, квик 260922-wrg) и кнопкой на
// анкету. Текст вставляется только через h()/textContent — innerHTML с интерполяцией не
// используется (тот же сторож, что у остального app.js).
async function showPastSeasonState() {
  setMainButton(null);
  clear(navEl);
  const card = h("section", { class: "state", "data-state": "no-access" },
    h("div", { class: "icon" }, icon(STATE_ICONS["no-access"] || "alert-triangle")),
    h("h1", { text: chromeText("state_no_access", STATE_TITLES["no-access"] || "") }),
  );
  let heading = "";
  let ctaText = "";
  try {
    const status = await api("/hub/status");
    heading = (status && status.heading) || "";
    ctaText = (status && status.cta_text) || "";
  } catch (_) {
    // fail-soft: /hub/status недоступен — запасной текст ниже.
  }
  card.append(h("p", {
    text: heading || chromeText("past_heading", "Разделы откроются после новой анкеты. Обновите анкету, чтобы снова открыть задания, баллы и рейтинг."),
  }));
  card.append(h("div", { class: "actions" },
    h("a", { class: "btn", href: "#/form", text: ctaText || chromeText("past_cta", "Обновить анкету") }),
    h("a", { class: "btn ghost", href: homeHash(), text: chromeText("home", "На главную") }),
  ));
  clear(screenEl);
  screenEl.append(card);
}

// ── навигация ────────────────────────────────────────────────────────────────────────────
let me = null;
let sectionLabels = {};

export function visibleNav() {
  if (!me) return [];
  return NAV.filter((item) => {
    if (!me.sections) return false;
    // Админ-монеты: сырой раздел (manager_coins_available). Старый клиент без поля
    // остаётся на sections.coins. Плитка делегата #/coins маску делегации сохраняет.
    if (item.hash === "#/admin-coins") {
      const raw = me.manager_coins_available;
      if (!(raw != null ? raw : me.sections.coins)) return false;
    } else if (!me.sections[item.section]) return false;
    // Анкета доступна незарегистрированному/pending/rejected (form_gate, D-10/D-24) —
    // остальные делегатские разделы только approved-делегату.
    if (item.delegate) return item.section === "form" ? Boolean(me.form_access) : Boolean(me.is_delegate);
    if (item.staffOnly && me.is_delegate) return false;
    const caps = Array.isArray(me.caps) ? me.caps : [];
    if (item.anyCap) return item.anyCap.some((c) => caps.includes(c));
    return caps.includes(item.cap) && (!item.alsoCap || caps.includes(item.alsoCap));
  });
}

function homeHash() {
  const items = visibleNav();
  if (NAV_LAYOUT === "hub") {
    // D-24: делегат без заявки / с незаконченным черновиком открывает приложение сразу на
    // анкете (решает сервер — me.form_first); в хаб можно вернуться (navigate("#/hub")).
    if (me && me.form_first && items.some((item) => item.hash === "#/form")) return "#/form";
    if (items.length) return "#/hub";
    // moderate_amb не пункт NAV: при закрытой анкете и пустом visibleNav роутер
    // иначе остаётся на "#/" и рисует no-access раньше renderHub. Другие капы
    // и человек без прав по-прежнему получают "#/".
    const caps = me && Array.isArray(me.caps) ? me.caps : [];
    if (caps.includes("moderate_amb")) return "#/hub";
    return "#/";
  }
  return items.length ? items[0].hash : "#/";
}

function isActive(activeHash, hash) {
  return activeHash === hash || activeHash.startsWith(`${hash}/`);
}

function navLabel(item) {
  return labelText(item.label || sectionLabels[item.section] || item.section);
}

// «Ещё» (раскладка A, nav.html:186-192) — оверлей, не маршрут: закрывается тапом вне листа
// и Telegram BackButton'ом, на серверную часть никак не влияет.
let closeOverflowSheet = null;

function closeOverflowSheetIfOpen() {
  if (closeOverflowSheet) closeOverflowSheet();
}

function openOverflowSheet(items, activeHash) {
  closeOverflowSheetIfOpen();
  const backdrop = h("div", { class: "sheet-backdrop" });
  const sheet = h("div", { class: "sheet", role: "dialog", "aria-label": chromeText("nav_more_sheet", "Ещё разделы") });
  function close() {
    backdrop.remove();
    if (tg && tg.BackButton && backHandler) {
      tg.BackButton.offClick(backHandler);
      tg.BackButton.onClick(backToHistory);
      updateBackButton(location.hash);
    }
    closeOverflowSheet = null;
  }
  for (const item of items) {
    sheet.append(h("a", {
      href: item.hash,
      class: `sheet-item ${isActive(activeHash, item.hash) ? "active" : ""}`,
      "data-control": controlOf(item.hash) || null,
      onClick: close,
    },
      icon(NAV_ICONS[item.hash] || "chevron-right"),
      h("span", { text: navLabel(item) }),
    ));
  }
  backdrop.append(sheet);
  backdrop.addEventListener("click", (e) => { if (e.target === backdrop) close(); });
  document.body.append(backdrop);

  let backHandler = null;
  if (tg && tg.BackButton) {
    backHandler = close;
    tg.BackButton.offClick(backToHistory);
    tg.BackButton.onClick(backHandler);
    tg.BackButton.show();
  }
  closeOverflowSheet = close;
}

const TABBAR_MAX = 4;

// Раскладка A: нижний таб-бар из максимум четырёх позиций + «Ещё» (nav.html:186-192).
function renderTabbar(activeHash) {
  const items = visibleNav();
  const overflow = items.length > TABBAR_MAX ? items.slice(TABBAR_MAX - 1) : [];
  const primary = overflow.length ? items.slice(0, TABBAR_MAX - 1) : items;
  const bar = h("div", { class: "tabbar" });
  for (const item of primary) {
    bar.append(h("a", {
      href: item.hash,
      class: `tab ${isActive(activeHash, item.hash) ? "on" : ""}`,
      "data-control": controlOf(item.hash) || null,
    },
      icon(NAV_ICONS[item.hash] || "chevron-right"),
      h("span", { text: navLabel(item) }),
    ));
  }
  if (overflow.length) {
    const overflowActive = overflow.some((item) => isActive(activeHash, item.hash));
    bar.append(h("button", {
      type: "button",
      class: `tab more ${overflowActive ? "on" : ""}`,
      onClick: () => openOverflowSheet(overflow, activeHash),
    },
      icon("more-horizontal"),
      h("span", { text: chromeText("nav_more", "Ещё") }),
    ));
  }
  navEl.append(bar);
}

// Раскладка B: верхние табы, активная скроллится в зону видимости (nav.html:196-199).
function renderToptabs(activeHash) {
  const bar = h("div", { class: "toptabs" });
  for (const item of visibleNav()) {
    bar.append(h("a", {
      href: item.hash,
      class: isActive(activeHash, item.hash) ? "on" : null,
      "data-control": controlOf(item.hash) || null,
    },
      icon(NAV_ICONS[item.hash] || "chevron-right"),
      h("span", { text: navLabel(item) }),
    ));
  }
  navEl.append(bar);
  const activeEl = bar.querySelector(".on");
  if (activeEl) {
    activeEl.scrollIntoView({
      behavior: root.dataset.motion === "off" ? "auto" : "smooth",
      inline: "center",
      block: "nearest",
    });
  }
}

// Диспетчер раскладки (D-10) — единственное место, зависящее от NAV_LAYOUT; источник пунктов
// у всех трёх раскладок один и тот же — visibleNav() поверх NAV и прав.
function renderNav(activeHash) {
  clear(navEl);
  closeOverflowSheetIfOpen();
  if (NAV_LAYOUT === "tabbar") renderTabbar(activeHash);
  else if (NAV_LAYOUT === "toptabs") renderToptabs(activeHash);
  // "hub" (C) — панель навигации не рисуется вовсе: разделы живут плитками на #/hub.
}

// ── роутер ───────────────────────────────────────────────────────────────────────────────
let current = null; // { module, unmount }

function match(hash) {
  const path = (hash || "").replace(/^#/, "") || "/";
  for (const route of compiled) {
    const found = route.regex.exec(path);
    if (!found) continue;
    const params = {};
    route.names.forEach((name, i) => { params[name] = decodeURIComponent(found[i + 1]); });
    return { module: route.module, params };
  }
  return null;
}

function navigate(hash) {
  location.hash = hash;
}

// Кнопка чата «Настройки»: признак этого запуска. В ключ роли и в ключ режима не пишется.
let managerSettingsLaunch = false;
const visit = createVisit();

function pageVisibility() {
  try {
    return document.visibilityState || "visible";
  } catch (_) {
    return "visible";
  }
}

function staffPreview() {
  try {
    return Boolean(document.querySelector("[data-staff-preview]"));
  } catch (_) {
    return false;
  }
}

function sendVisit(result) {
  if (!result || !result.post) return;
  for (const row of result.post) postInteraction(row);
}

function analyticsScreen(hash) {
  const named = screenOf(hash);
  if (named !== "hub") return named;
  try {
    const role = screenEl && screenEl.dataset ? screenEl.dataset.hubRole : "";
    if (role === "manager") return "manager_hub";
  } catch (_) {
    // нет DOM — остаётся делегатский hub
  }
  return "hub";
}

function publishVisit(hash) {
  try {
    sendVisit(visit.render({
      visibility: pageVisibility(),
      preview: staffPreview(),
      rendered: true,
      error: false,
      background: false,
      hash,
      currentHash: location.hash,
      screen: analyticsScreen(hash),
      now: Date.now(),
      uiVersion: ds.uiVersion || "unknown",
    }));
  } catch (_) {
    // сбор не должен ломать экран
  }
}

export function publishCurrentVisit() {
  publishVisit(location.hash);
}

export function managerSettingsLaunchOn() {
  return managerSettingsLaunch;
}

export function applyRoleScreenTexts(profile, role) {
  const texts = role === "manager" ? profile.manager_screen_texts : profile.delegate_screen_texts;
  applyServerTexts({ screen_texts: texts || profile.screen_texts });
}

async function route() {
  if (terminal) return;
  // Снимаем направление СРАЗУ — любая ветка выхода ниже (missing/showState/ошибка) не должна
  // оставлять "back" залипшим для следующего обычного перехода вперёд.
  const dir = navDirection;
  navDirection = "fwd";
  let hash = location.hash;
  // Telegram Web (K/A) открывает вебвью с фрагментом собственных параметров
  // (#tgWebAppData=…&tgWebAppVersion=…) — это не наш маршрут, а транспорт initData.
  // Кнопка с собственным фрагментом (#/qr-card-layout) получает хвост через & или ?:
  // #/qr-card-layout&tgWebAppData=… Роутер тогда не узнаёт экран и показывает
  // «Раздел пока недоступен». Хвост срезаем, свой маршрут оставляем.
  // Без сброса чистого #tgWebApp… каждый первый вход попадал в showState("missing")
  // вместо хаба — находка живой приёмки 19-10.
  const gluedTg = hash.search(/[?&]tgWebApp/);
  if (gluedTg !== -1) hash = hash.slice(0, gluedTg);
  if (hash.startsWith("#tgWebApp")) hash = "";
  if (hash && hash !== "#" && hash !== "#/" && hash !== location.hash) {
    location.replace(hash);
    return;
  }
  if ((!hash || hash === "#/" || hash === "#")
      && /(?:^|[?&])open=settings(?:&|$)/.test(String(location.search || ""))) {
    managerSettingsLaunch = true;
  }
  if (!hash || hash === "#/" || hash === "#") {
    hash = managerSettingsLaunchOn() && me && me.caps?.length ? "#/hub" : homeHash();
    if (hash === "#/") {
      renderNav("");
      showState("no-access");
      return;
    }
    location.replace(hash);
    return;
  }

  const target = match(hash);
  renderNav(hash);
  updateBackButton(hash);
  setMainButton(null);
  if (current && typeof current.unmount === "function") {
    try { current.unmount(); } catch (_) { /* экран сам виноват */ }
  }
  current = null;

  if (!target) {
    showState("missing");
    return;
  }

  clear(screenEl);
  screenEl.append(h("div", { class: "loading", text: chromeText("loading", "Загрузка…") }));

  let mod;
  try {
    mod = await import(`./${target.module}`);
  } catch (_) {
    // Файл экрана ещё не положен (планы фазы добавляют их постепенно) — не белый лист.
    showState("missing");
    return;
  }
  if (location.hash !== hash) return; // пока грузили — ушли дальше
  if (!mod || typeof mod.render !== "function") {
    showState("missing");
    return;
  }
  current = { module: target.module, unmount: mod.unmount };
  const delegateRoute = NAV.some(item => item.delegate && item.hash === hash)
    || ["screens/card.js", "screens/submit.js", "screens/status.js"].includes(target.module);
  applyRoleScreenTexts(me, delegateRoute || target.module === "screens/hub.js" ? "delegate" : "manager");
  clear(screenEl);
  try {
    await mod.render(screenEl, target.params, { me, tg, h, esc, setMainButton, navigate, showState, api });
    // Quick 260915-4mw (ANIM-01): анимируется ТОЛЬКО входящий контент — уводящая анимация
    // потребовала бы отложить отрисовку нового экрана на ~120мс, а route()/drawStep() рисуют
    // синхронно сразу после готовности данных; отложенная отрисовка сломала бы гонку «пока
    // грузили — ушли дальше» (проверка выше) и синхронные ожидания вызывающих. Визуально
    // «въезд справа/слева» и так читается как направление перехода без анимации ухода.
    slideIn(screenEl, dir);
    if (!screenEl.querySelector(".state, .error-inline")) publishVisit(hash);
  } catch (err) {
    if (err instanceof ApiError) return; // api() уже показал экран состояния (если нужно)
    clear(screenEl);
    screenEl.append(h("div", { class: "error-inline", text: chromeText("open_error", "Не получилось открыть экран. Попробуйте ещё раз.") }));
  }
}

// ── старт ────────────────────────────────────────────────────────────────────────────────
async function start() {
  bootstrapTelegram();
  setAuthErrorHandler((state, payload) => {
    // Квик 260923-en2: past_season — отдельный человеческий экран с кнопкой на анкету, не
    // общий no-access с кодовым именем kind в детали.
    if (state === "no-access" && payload && payload.kind === "past_season") {
      showPastSeasonState();
      return;
    }
    if (state !== "no-access") {
      showState(state);
      return;
    }
    const denial = denialPresentation(payload);
    showState(state, denial.text || null, denial.diag);
  });
  try {
    sectionLabels = JSON.parse(ds.sectionLabels || "{}");
  } catch (_) {
    sectionLabels = {};
  }

  // Без initData всё равно спрашиваем /me: у менеджера в браузере может быть cookie
  // дашборда. 401 no_auth приведёт на «Откройте через бота» через обработчик api().
  try {
    me = await api("/me");
  } catch (err) {
    if (!(err instanceof ApiError) || err.status >= 500 && err.reason !== "miniapp_off") {
      showState("no-access", chromeText("server_down", "Сервер не ответил — попробуйте позже"));
    }
    return;
  }
  // Токен доступа к файлам (quick 260910-w3j) — до первой отрисовки экрана, иначе первый же
  // <img> (лого/аватар/стикер) отрисуется без него.
  setFileToken(me.file_token);
  // Задача «Mini App на английском»: переведённые версии оболочечных текстов (навигация,
  // обзор перед отправкой, ошибки) — ДО первого route(), иначе screenText()/formV2Text()
  // уже замемоизировали бы русский из data-атрибута оболочки.
  bindSectionLabels((labels) => {
    sectionLabels = labels || {};
    if (!terminal) renderNav(location.hash);
  });
  applyServerTexts(me);
  if (me.section_labels) {
    // `sectionLabels` здесь уже прочитан из старого (русского) `ds.sectionLabels` строкой
    // выше — applyServerTexts() обновил сам DOM-атрибут (для hub.js и соседей, которые парсят
    // его самостоятельно), а этот локальный кеш нав-бара app.js нужно досинхронизировать явно.
    sectionLabels = me.section_labels;
  }
  // Бренд-паттерн hero (D-17/D-04): класс на <body>, CSS сам гейтит motion "full" внутри.
  body.classList.toggle("pattern-enabled", Boolean(me.pattern_enabled));
  window.addEventListener("hashchange", route);
  // Minimal DOM in node harnesses has no document listeners; real browsers do.
  if (typeof document.addEventListener === "function") document.addEventListener("visibilitychange", () => {
    try {
      if (pageVisibility() !== "visible") return;
      sendVisit(visit.reveal({
        visibility: "visible",
        hash: location.hash,
        currentHash: location.hash,
        now: Date.now(),
        uiVersion: ds.uiVersion || "unknown",
      }));
    } catch (_) {
      // сбор не должен ломать экран
    }
  });
  if (typeof document.addEventListener === "function") document.addEventListener("click", (event) => {
    try {
      const target = event.target;
      const node = target && target.closest ? target.closest("[data-control], a[href]") : null;
      if (!node || typeof node.getAttribute !== "function") return;
      sendVisit(visit.press({
        visibility: pageVisibility(),
        preview: staffPreview(),
        hash: node.getAttribute("href") || "",
        button: node.getAttribute("data-control") || "",
        now: Date.now(),
        uiVersion: ds.uiVersion || "unknown",
      }));
    } catch (_) {
      // сбор не должен ломать экран
    }
  });
  await route();
}

start();
