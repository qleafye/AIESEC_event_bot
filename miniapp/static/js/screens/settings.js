// Экран настроек (фаза 22, D-01…D-15; фаза 40: полки больше не первый экран).
//   #/settings         — без кода: пишет режим менеджера и открывает #/hub. Ряды плиток
//                        здесь не рисуются. Подписи входов живут в хабе, не в этом файле.
//   #/settings/{code}  — редактор. Старый код раздела или виртуальный row-* (только своя
//                        пачка ключей). Заголовок и назад — прежний механизм app.js, экран
//                        свою кнопку «назад» не рисует. Поиск по подписи — внутри раздела.
//   #/settings/{code}/{key} — тот же редактор, ключ раскрыт. Гибридное сохранение
//                        (тумблер сразу, остальное пакетом с diff/confirm/stale) то же.
//
// Экран — ПОТРЕБИТЕЛЬ `form.js` (план 22-03): ни одного собственного контрола по типу поля,
// ни одной надписи литералом — все тексты идут из `texts` ответа `GET .../settings/all`
// (реестр `miniapp_settings_*`). Заголовки экрана/раздела — из `document.body.dataset.
// sectionLabels`/`section.label` (тот же приём, что screens/hub.js::sectionLabelsFromDom), а
// не литералом.
//
// D-08/D-09 (гибридное сохранение, «изменено в боте» stale-сверка) переживают переход между
// разделами: `pending`/`fileNames`/`originalItems` — МОДУЛЬНЫЕ карты (не пересоздаются в
// render()), тот же приём, что `activeScrollHandler`/`activeDiffCleanup` ниже — правка,
// начатая на одном разделе и не сохранённая, не теряется при переходе на другой раздел или
// на стартовый экран назад; плавающая панель «Сохранить N изменений» на странице раздела
// показывает ОБЩЕЕ число несохранённых правок по всем разделам сразу и одним batch сохраняет
// все разом (сервер уже давно это умеет — `settings/batch` не завязан на «текущий» раздел).

import { emptyState, errorState, labelText, formatCount, formV2Text, applyServerTexts, screenText } from "../ui.js";
import { icon } from "../icons.js";
import { haptic } from "../motion.js";
import { MAX_SIDE_ASSET, shrinkPhoto } from "../photo_shrink.js";
import {
  field, setFieldState, settingSpec, confirmBox, fitTextareas,
  searchFilter, highlightMatch, suggestTerms,
  errorText, isAuthError as isAuthErrorBase,
} from "../form.js";

// "not_editable" — единственная причина 403 у этого экрана, которая НЕ гейт авторизации
// (перенос конвенции task_edit.js/старого settings.js — план 21-04).
const AUTH_EXCEPT_REASONS = ["not_editable"];
export function createThemePreviewRequest(request, onSuccess, onFailure) {
  let generation = 0;
  let active = true;
  return {
    invalidate() { return ++generation; },
    async run(ticket, changes) {
      try {
        const result = await request(changes);
        if (active && ticket === generation) onSuccess(result);
      } catch (error) {
        if (active && ticket === generation) onFailure(error);
      }
    },
    dispose() { active = false; ++generation; },
  };
}
function isAuthError(err) {
  return isAuthErrorBase(err, AUTH_EXCEPT_REASONS);
}

// Phase 30 (30-07, задача 2, A2-08, 30-UI-SPEC.md § «Экран менеджера "Анкета мероприятия"»,
// артборд 13): блок «Анкета мероприятия» — таблица восьми строк-тумблеров. Её открывает
// и старый раздел «form», и хаб «Вопросы анкеты» (row-questions). Порядок не менять даже для
// читаемости кода). `text` — префикс имени в `formV2Text`/`page.py::FORM_V2_TEXT_KEYS`
// (план 30-07 задача 1), не код настройки — код настройки менеджер нигде не видит.
const FORM_MANAGER_MASTER_KEY = "reg_form_v2_enabled";
const FORM_MANAGER_ROWS = [
  { key: "reg_form_chips", text: "chips" },
  { key: "reg_form_lookup_search", text: "lookup_search" },
  { key: "reg_form_edu_card", text: "edu_card" },
  { key: "reg_form_repeatable", text: "repeatable" },
  { key: "reg_form_limit_counter", text: "limit_counter" },
  { key: "reg_form_status_screen", text: "status_screen" },
  { key: "reg_form_header_settings", text: "header_settings" },
  { key: "reg_form_haptics", text: "haptics" },
];
const FORM_MANAGER_KEYS = new Set([FORM_MANAGER_MASTER_KEY, ...FORM_MANAGER_ROWS.map((r) => r.key)]);

// Хаб «Вопросы анкеты» — строка row-questions, в неё попадают только тексты.
// Тумблеры новой анкеты лежат в разделе form и сами в строку не входят.
function collectFormManagerItems(payload) {
  const found = new Map();
  for (const section of payload.sections || []) {
    for (const item of section.toggles || []) {
      if (FORM_MANAGER_KEYS.has(item.base_key)) found.set(item.base_key, item);
    }
  }
  return found;
}

// Свёртка групп переживает перезаход (WEB-SET-02, UI-SPEC «Каркас страницы» п.4) — тот же
// приём try/catch, что HUB_MODE_KEY/ONBOARDING_KEY в screens/hub.js: недоступный localStorage
// (приватный режим) не блокирует экран, просто каждый заход отрисовывает свёртку по умолчанию.
const COLLAPSE_PREFIX = "aiesec_miniapp_settings_collapsed_v1:";

function loadCollapsed(token) {
  try {
    const v = localStorage.getItem(COLLAPSE_PREFIX + token);
    return v === "1" ? true : (v === "0" ? false : null);
  } catch (_) {
    return null;
  }
}

function saveCollapsed(token, collapsed) {
  try {
    localStorage.setItem(COLLAPSE_PREFIX + token, collapsed ? "1" : "0");
  } catch (_) { /* приватный режим/недоступный localStorage — деградация к умолчанию */ }
}

// Подписи разделов — те же данные, что читает hub.js (data-атрибут шаблона, не литерал).
function sectionLabelsFromDom() {
  try {
    return JSON.parse(document.body.dataset.sectionLabels || "{}");
  } catch (_) {
    return {};
  }
}

function defaultDisplayText(item) {
  const d = item.default;
  if (d == null) return "";
  if (Array.isArray(d)) return d.join(", ");
  if (d === true) return "on";
  if (d === false) return "off";
  // UAT 07.09 (T-d6t-05): дефолт enum-ключа с подписями — подпись, не код.
  if (item.option_labels && item.option_labels[d]) return item.option_labels[d];
  return String(d);
}

// Значение контрола (может быть массивом/числом/файлом) -> строка для POST settings/batch
// (сервер типизирует сам, `_parse_setting`/`validate_setting_value`, тот же приём, что бот).
function toBatchValue(v) {
  if (v == null) return null;
  if (Array.isArray(v)) return v.join(";");
  return String(v);
}

// D006: base пакета — локальная строка ключа, не эффективное raw.
// У города без своей записи local_raw пустой, а raw — общий «off». Контракт local
// говорит серверу, что null — отсутствие строки, а «off» — записанный «off».
// Старый ответ без поля local_raw по-прежнему сверяется по raw.
function batchBase(item) {
  if (!item) return null;
  if (Object.prototype.hasOwnProperty.call(item, "local_raw")) return item.local_raw;
  return item.raw ?? null;
}

function batchRequest(version, changes, base, confirm) {
  return { changes, base, confirm, base_contract: "local", assignment_version: version };
}

// «Станет» в diff-строке (WEB-SET-03) — человеческий предпросмотр локально изменённого
// значения без похода на сервер: enum/список хранят уже человекочитаемые опции (D-05),
// сброс (v === null) показывает дефолт реестра.
function humanDisplayValue(item, v, fileNames) {
  if (v == null) return defaultDisplayText(item);
  if (Array.isArray(v)) return v.join(", ");
  if ((item.type === "photo" || item.type === "file") && fileNames && fileNames.has(item.key)) {
    return fileNames.get(item.key);
  }
  // UAT 07.09 (T-d6t-05): «станет» для enum с подписями — подпись кода, не сам код.
  if (item.option_labels && item.option_labels[v]) return item.option_labels[v];
  return String(v);
}

// Панель «Сохранить N» для письма делегата ждёт, пока на экране уже есть текст
// с подставленными датой и суммой. Пока штамп черновика не совпал — кнопки нет.
function delegateStamp(value) {
  if (value == null) return "\0";
  if (Array.isArray(value)) return value.join(";");
  return String(value);
}

function saveBarState(entries, items, seen) {
  let waiting = false;
  for (const entry of entries) {
    const item = items[entry.key];
    if (item && item.delegate_preview && seen[entry.key] !== delegateStamp(entry.value)) waiting = true;
  }
  return { visible: entries.length > 0 && !waiting, waiting };
}

// Маркер состояния строки (UI-SPEC §Color/Typography): per-city приоритетнее default/set/
// not-set (D-03/D-04). `item.key !== item.base_key` — признак композитного ключа выбранного
// города (per_city_key), сервер отдаёт его только когда шапка города указывает конкретный
// город (роутер miniapp/routers/settings.py::_item_for).
function markerFor(item, texts) {
  const isComposite = item.key !== item.base_key;
  if (isComposite) {
    return item.is_city_override
      ? { text: texts.miniapp_settings_city_own_badge_text || "", cls: "is-set" }
      : { text: texts.miniapp_settings_city_default_badge_text || "", cls: "is-default" };
  }
  if (item.per_city && item.city_override_count > 0) {
    return {
      text: (texts.miniapp_settings_city_override_count_text || "").replace("{count}", String(item.city_override_count)),
      cls: "is-set",
      overrideLabels: item.city_override_labels || [],
    };
  }
  const empty = item.display === "" || item.display == null;
  if (item.is_default) {
    return {
      text: empty ? (texts.miniapp_settings_value_not_set_text || "") : (texts.miniapp_settings_value_default_text || ""),
      cls: "is-default",
    };
  }
  return { text: texts.miniapp_settings_value_set_text || "", cls: "is-set" };
}

// ── состояние сессии (D-08/D-09 «переживает переход между разделами», см. докстринг файла) ──
// МОДУЛЬНЫЕ карты — не пересоздаются в render(), живут, пока не сохранены/отменены или пока
// не перезагрузится страница целиком (ESM-модуль переживает переход между хэшами, как и
// activeScrollHandler/activeDiffCleanup ниже — тот же приём).
const pending = new Map(); // ключ -> значение с контрола (ещё не строка для сети, D-08)
const fileNames = new Map(); // key -> имя выбранного файла (для diff-предпросмотра photo/file)
const delegateShownStamp = new Map(); // key -> delegateStamp значения, чей текст делегата уже на экране
const delegateShownText = new Map(); // key -> этот текст (после сброса поле показывает его, не пустоту)
const pendingResetKind = new Map(); // key -> "city" | "default", пока черновик — сброс (value null)
const delegatePreviewFailed = new Set();
const originalItems = new Map(); // key -> последний ПОДТВЕРЖДЁННЫЙ сервером item — источник
// правды для diff «было», base батча и repaint; накапливается по мере посещения разделов, не
// очищается при уходе с раздела — иначе diff/stale по ключу с ДРУГОГО раздела не нашёл бы item.
let registrationEditable = new Map();
function setOriginal(item) { originalItems.set(item.key, item); }

function markDelegateShown(key, value, text) {
  delegateShownStamp.set(key, delegateStamp(value));
  delegateShownText.set(key, text == null ? "" : String(text));
  delegatePreviewFailed.delete(key);
}

function clearDelegateShown(key) {
  delegateShownStamp.delete(key);
  delegateShownText.delete(key);
  delegatePreviewFailed.delete(key);
  pendingResetKind.delete(key);
}

let stopDelegatePreview = () => {};
let stopThemePreview = () => {};

// Task 260915-skg (P6): single-flight guard для `GET /admin/settings/all`. Корень настроек
// реестр не читает. Вызов один — загрузка раздела (renderSection). Повторный вход (onCityPick,
// хвост saveToggle) берёт ЭТОТ промис, если он уже летит, иначе заводит новый и снимает его
// в finally.
let allInFlight = null;

// Слушатели живут вне замыкания render() (модульные переменные), чтобы unmount() мог снять
// именно те, что завёл последний render() (паттерн card.js/review.js).
let activeScrollHandler = null;
let activeDiffCleanup = null;

export async function render(root, params, ctx) {
  // Квик 260915-skg (P5): результат поиска несёт третий сегмент hash (`#/settings/{code}/{key}`)
  // — та же страница раздела, но с ключом, который нужно раскрыть и подсветить.
  if (params && params.code) return renderSection(root, params.code, ctx, params.key || null);
  return renderStart(root, ctx);
}

// Плоский список раздела — поиск по подписи внутри редактора, не второй дом.

export function sectionItemsFlat(section, cityHeader) {
  const out = section.toggles.filter((item) => item.editable !== false);
  for (const group of section.groups) {
    const editable = group.items.filter((item) =>
      item.editable !== false && (cityHeader || item.base_key !== "city_reg_close_date"));
    out.push(...editable);
    // D-17 Task 3: party/short трек-композиты матрицы — свои ключи (не входят в group.items,
    // у них нет item_spec с сервера), но должны находиться поиском и считаться в точке
    // pending на плитке раздела наравне с обычными настройками (докстринг файла).
    if (group.matrix) {
      const byKey = new Map(editable.map((item) => [item.key, item]));
      for (const row of group.matrix.rows) {
        const full = byKey.get(row.full.key);
        if (!full) continue;
        out.push(
          { key: row.party.key, label: row.label, search_terms: full.search_terms },
          { key: row.short.key, label: row.label, search_terms: full.search_terms },
        );
      }
    }
  }
  return out;
}

// Коды строк настроек. Подписи живут в хабе; здесь только отбор ключей из
// уже пришедшего settings/all. Неизвестный код остаётся прежним редактором раздела.
const MANAGER_MODE_KEY = "aiesec_miniapp_manager_mode_v1";

const ROW_CODES = [
  "row-menu",
  "row-texts",
  "row-questions",
  "row-reminders",
  "row-pay",
  "row-chat",
  "row-amb",
  "row-rare",
];

const ROW_FILTERS = {
  "row-menu": { groups: new Set(["menu"]) },
  "row-texts": { groups: new Set(["menu_labels"]), regText: true },
  "row-questions": { groups: new Set(["reg_questions", "reg_prompts"]) },
  "row-reminders": {
    prefixes: ["session_enroll_"],
    keys: new Set([
      "pending_reminder_enabled",
      "nudge_enabled",
      "quiet_hours_enabled",
      "quiet_hours_start",
      "quiet_hours_end",
      "quiet_hours_manager_notice_text",
      "payment_reminders_enabled",
    ]),
  },
  "row-pay": {
    groups: new Set(["pay", "consent"]),
    keys: new Set(["payment_enabled"]),
    skip: new Set(["payment_reminders_enabled"]),
  },
  "row-chat": {
    groups: new Set(["chat"]),
    keys: new Set(["chat_tracking_enabled"]),
    skip: new Set(["chat_rules_social_tasks"]),
  },
  "row-amb": { groups: new Set(["amb"]) },
  "row-rare": {
    groups: new Set(["miniapp", "system", "dashboard"]),
    prefixes: ["event_city_", "daily_digest_"],
    tail: true,
  },
};

const ROW_GROUP_ORDER = {
  "row-texts": ["menu_labels", "reg"],
  "row-questions": ["reg_questions", "reg_prompts"],
  "row-pay": ["pay", "consent"],
  "row-rare": ["miniapp", "system", "dashboard"],
};

// event/form/apps/pay/amb/manage/data остаются редактором, но ключ строки и ключи
// на delegation_ из них выпадают. Группы party, game, sheets, event целиком не
// снимаются: своей строки нет, чат их ещё редактирует. «Новый сезон» сюда не рисуется.
const OLD_SECTION_CODES = new Set(["event", "form", "apps", "pay", "amb", "manage", "data"]);
const SETTINGS_ROW_HIDDEN = new Set(["chat_rules_social_tasks"]);

function itemBase(item) {
  return (item && (item.base_key || item.key)) || "";
}

function rowClaims(row, item, groupToken) {
  const base = itemBase(item);
  if (!base || base.startsWith("delegation_") || SETTINGS_ROW_HIDDEN.has(base)) return false;
  const spec = ROW_FILTERS[row];
  if (!spec) return false;
  if (spec.skip && spec.skip.has(base)) return false;
  if (spec.groups && spec.groups.has(groupToken)) return true;
  if (spec.regText && groupToken === "reg" && (item.type === "text" || item.type === "textarea")) {
    return true;
  }
  if (spec.keys && spec.keys.has(base)) return true;
  if (spec.prefixes) {
    for (const prefix of spec.prefixes) {
      if (!base.startsWith(prefix)) continue;
      if (spec.tail && claimedByOtherRow(item, groupToken, row)) return false;
      return true;
    }
  }
  return false;
}

function claimedByOtherRow(item, groupToken, except) {
  for (const row of ROW_CODES) {
    if (row === except) continue;
    if (rowClaims(row, item, groupToken)) return true;
  }
  return false;
}

function claimedByAnyRow(item, groupToken) {
  for (const row of ROW_CODES) {
    if (rowClaims(row, item, groupToken)) return true;
  }
  return false;
}

function dropFromOldSection(item, groupToken) {
  const base = itemBase(item);
  if (base.startsWith("delegation_") || SETTINGS_ROW_HIDDEN.has(base)) return true;
  return claimedByAnyRow(item, groupToken);
}

function takeGroup(group, items) {
  if (!items.length) return null;
  const copy = { token: group.token, label: group.label, items };
  const full = items.length === (group.items || []).length;
  if (full) {
    if (group.matrix) copy.matrix = group.matrix;
    if (group.theme_preview) copy.theme_preview = true;
  }
  // Строка хаба забирает не всю группу: «Оплата» пропускает напоминание.
  // Без куч buildGroupCard не вызывает appendFeatureBody и рисует плоский список.
  if (!group.piles) return copy;
  const bases = new Set(items.map((item) => itemBase(item)).filter(Boolean));
  const keep = (keys) => (keys || []).filter((key) => bases.has(key));
  copy.piles = group.piles.map((pile) => ({
    token: pile.token,
    label: pile.label,
    keys: keep(pile.keys),
  }));
  if (group.rare) copy.rare = { label: group.rare.label, keys: keep(group.rare.keys) };
  if (group.status_lines) copy.status_lines = group.status_lines;
  if (group.empty_text) copy.empty_text = group.empty_text;
  return copy;
}

function orderGroups(code, groups) {
  const pref = ROW_GROUP_ORDER[code];
  if (!pref) return groups;
  const rank = new Map(pref.map((token, i) => [token, i]));
  return groups.slice().sort((a, b) => {
    const ra = rank.has(a.token) ? rank.get(a.token) : pref.length;
    const rb = rank.has(b.token) ? rank.get(b.token) : pref.length;
    return ra - rb;
  });
}

function sectionForRow(payload, code) {
  const seen = new Set();
  const toggles = [];
  const buckets = new Map();
  const order = [];
  for (const section of payload.sections || []) {
    for (const item of section.toggles || []) {
      if (!rowClaims(code, item, null) || seen.has(item.key)) continue;
      seen.add(item.key);
      toggles.push(item);
    }
    for (const group of section.groups || []) {
      const picked = [];
      for (const item of group.items || []) {
        if (!rowClaims(code, item, group.token) || seen.has(item.key)) continue;
        seen.add(item.key);
        picked.push(item);
      }
      if (!picked.length) continue;
      buckets.set(group.token, { group, items: picked });
      order.push(group.token);
    }
  }
  const groups = orderGroups(
    code,
    order.map((token) => takeGroup(buckets.get(token).group, buckets.get(token).items)).filter(Boolean),
  );
  return {
    token: code,
    label: labelText(sectionLabelsFromDom().settings || ""),
    toggles,
    groups,
  };
}

function filterOldSection(section) {
  const toggles = [];
  for (const item of section.toggles || []) {
    if (!dropFromOldSection(item, null)) toggles.push(item);
  }
  const groups = [];
  for (const group of section.groups || []) {
    const items = [];
    for (const item of group.items || []) {
      if (!dropFromOldSection(item, group.token)) items.push(item);
    }
    const copy = takeGroup(group, items);
    if (copy) groups.push(copy);
  }
  return { ...section, toggles, groups };
}

export function resolveSection(payload, code) {
  if (ROW_FILTERS[code]) return sectionForRow(payload, code);
  const found = (payload.sections || []).find((s) => s.token === code) || null;
  if (!found || !OLD_SECTION_CODES.has(code)) return found;
  return filterOldSection(found);
}

function renderStart(root, ctx) {
  const { navigate } = ctx;
  try {
    localStorage.setItem(MANAGER_MODE_KEY, "settings");
  } catch (_) { /* приватный режим — хаб откроется и без записанного режима */ }
  navigate("#/hub");
}

// ══ Страница одного раздела: группы/строки + гибридное сохранение ════════════════════════

async function renderSection(root, code, ctx, targetKey) {
  const { h, api, me, navigate, tg } = ctx;

  // ── состояние экрана (per-render; pending/fileNames/originalItems — модульные, см. верх
  // файла) ─────────────────────────────────────────────────────────────────────────────────
  let texts = {};
  let payload = null;
  let section = null;
  const itemIndex = new Map(); // key -> { item, el } — ТЕКУЩЕЕ отображение этой страницы
  const groupCollapsedState = new Map(); // token -> bool
  // D-17 Task 3: ячейки матрицы «трек × вопрос» не проходят через buildRow()/itemIndex
  // (у них нет отдельной строки-field, три тумблера сидят в одной строке вопроса) — свой
  // маленький реестр key -> paint(value) перекрашивает только сам тумблер, updateBatchBar()
  // зовёт его вместе с обычной перерисовкой (единая точка «что-то в pending изменилось»).
  const matrixCellPaint = new Map();
  let busyToggle = false;
  let busyBatch = false;

  // Правка, начатая на другом разделе и ещё не сохранённая (module-scope pending), не должна
  // молча исчезать с глаз при возврате на её раздел — строка показывает именно ЧЕРНОВИК, не
  // забытое сервером значение (D-08/D-09, докстринг файла).
  function withPendingOverride(item) {
    if (!pending.has(item.key)) return item;
    const v = pending.get(item.key);
    if (v == null && pendingResetKind.has(item.key)) {
      const shown = delegateShownText.has(item.key) ? delegateShownText.get(item.key) : defaultDisplayText(item);
      const city = pendingResetKind.get(item.key) === "city";
      return { ...item, value: shown, display: shown, is_default: !city, is_city_override: false };
    }
    return { ...item, value: v, display: humanDisplayValue(item, v, fileNames), is_default: v == null };
  }

  // ── статичный каркас ──────────────────────────────────────────────────────────────────
  const title = h("h1", {});
  const searchInput = h("input", {
    class: "input", type: "search", disabled: true,
    onInput: () => onSearchInput(),
  });
  const searchClear = h("button", {
    class: "settings-search-clear hidden", type: "button",
    onClick: () => { searchInput.value = ""; onSearchInput(); searchInput.focus(); },
  }, icon("x"));
  const searchField = h("div", { class: "search-field" }, icon("search"), searchInput, searchClear);
  const searchCount = h("p", { class: "settings-search-count", "aria-live": "polite" });
  const searchEmpty = h("div", { class: "settings-search-empty hidden" });
  const searchBar = h("div", { class: "settings-search" }, searchField, searchCount, searchEmpty);
  const resultsWrap = h("div", { class: "hidden" });
  const cityBar = h("div", { class: "choice-chips hidden" });
  const stateWrap = h("div"); // скелетон / ошибка загрузки
  const sectionsWrap = h("div");

  root.append(title, searchBar, resultsWrap, cityBar, stateWrap, sectionsWrap);

  if (activeScrollHandler) { window.removeEventListener("scroll", activeScrollHandler); activeScrollHandler = null; }
  if (activeDiffCleanup) { activeDiffCleanup(); activeDiffCleanup = null; }
  function onScroll() {
    searchBar.classList.toggle("scrolled", window.scrollY > 0);
  }
  activeScrollHandler = onScroll;
  window.addEventListener("scroll", onScroll, { passive: true });

  function renderSkeleton(withText) {
    const bars = Array.from({ length: 6 }, () => {
      const bar = h("div", { class: "card" });
      bar.style.height = "48px";
      bar.style.opacity = ".5";
      return bar;
    });
    stateWrap.replaceChildren(
      ...[withText && texts.miniapp_settings_loading_text ? h("p", { class: "muted", text: texts.miniapp_settings_loading_text }) : null, ...bars].filter(Boolean),
    );
  }

  function clearState() {
    stateWrap.replaceChildren();
  }

  // ── шапка города (D-04) — тот же set_admin_city, что у бота; переключение перечитывает
  // весь settings/all (значения/маркеры per-city зависят от выбранного города). ───────────
  function buildCityBar(cityHeader) {
    cityBar.replaceChildren();
    if (!cityHeader) {
      cityBar.classList.add("hidden");
      return;
    }
    cityBar.classList.remove("hidden");
    const choices = [];
    if (cityHeader.can_select_all) {
      choices.push({ code: cityHeader.all_cities, label: cityHeader.all_cities_label });
    }
    for (const c of cityHeader.cities) choices.push(c);
    for (const c of choices) {
      cityBar.append(h("button", {
        class: `chip-choice${cityHeader.selected === c.code ? " chosen" : ""}`,
        type: "button", text: c.label,
        onClick: () => onCityPick(c.code),
      }));
    }
  }

  let cityBusy = false;
  async function onCityPick(code) {
    if (cityBusy || (payload && payload.city_header && payload.city_header.selected === code)) return;
    // У каждой колонки свои городские ключи. Нельзя смешивать в одном пакете
    // несохранённые ответы прежнего города с настройками следующего.
    if ([...pending.keys()].some((key) => matrixCellPaint.has(key))) {
      openDiffDialog();
      return;
    }
    cityBusy = true;
    try {
      await api("/admin/settings/city", { method: "POST", body: { code } });
      await loadAndRender();
    } catch (err) {
      if (!isAuthError(err)) showToast(errorText(err, texts.miniapp_settings_error_toast_text || ""), "warn");
    } finally {
      cityBusy = false;
    }
  }

  // ── тост ─────────────────────────────────────────────────────────────────────────────────
  const toast = h("div", { class: "settings-toast chip off" }, icon("check"), h("span", {}));
  let toastTimer = null;
  function showToast(text, kind) {
    if (!text) return;
    toast.className = `settings-toast chip ${kind === "warn" ? "warn" : "success"}`;
    toast.querySelector("span").textContent = text;
    toast.classList.remove("off");
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(() => toast.classList.add("off"), 2400);
  }
  root.append(toast);

  // ── тумблер: сохраняется по касанию (D-08). Опасное направление — тот же confirmBox, что
  // сегодня, текст последствий — только с сервера (item.confirm_text, T-22-13). ────────────
  let dangerToggle = null;
  const dangerConfirm = confirmBox(h, {
    onConfirm: () => { if (dangerToggle) saveToggle(dangerToggle.item, dangerToggle.el, dangerToggle.next); },
  });
  root.append(dangerConfirm);

  function openDangerToggleConfirm(item, el, next) {
    dangerToggle = { item, el, next };
    dangerConfirm.querySelector("p").textContent = item.confirm_text || "";
    dangerConfirm.querySelector(".btn.danger").textContent = texts.miniapp_settings_diff_confirm_dangerous_cta_text || "";
    dangerConfirm.querySelector(".btn.ghost").textContent = texts.miniapp_settings_batch_discard_text || "";
    dangerConfirm.open();
  }

  // ── сброс к умолчанию / «как везде» (D-10) — очередь в общий пакет (value: null,
  // эквивалент «-» бота). Город и письмо делегата сначала показывают текст, который
  // делегат прочитает после сброса: ручка preview?after_reset ничего не пишет. ─────────────
  let resetTarget = null;
  let resetTicket = 0;
  const resetConfirm = confirmBox(h, {
    onConfirm: () => {
      if (!resetTarget) return;
      if (resetTarget.kind === "city") queueCityReset(resetTarget.item, resetTarget.shown);
      else queueReset(resetTarget.item, resetTarget.shown);
    },
  });
  root.append(resetConfirm);

  async function openResetConfirm(item, kind, anchor) {
    const ticket = ++resetTicket;
    let shown = defaultDisplayText(item);
    if (kind === "city" || item.delegate_preview) {
      try {
        const resp = await api(`/admin/settings/preview?key=${encodeURIComponent(item.key)}&after_reset=1`);
        shown = resp.text || "";
      } catch (err) {
        if (ticket !== resetTicket || isAuthError(err)) return;
        showToast(errorText(err, texts.miniapp_settings_error_toast_text || ""), "warn");
        return;
      }
    }
    if (ticket !== resetTicket) return;
    resetTarget = { item, kind, shown };
    resetConfirm.querySelector("p").textContent = (texts.miniapp_settings_reset_default_confirm_text || "")
      .replace("{default}", shown);
    resetConfirm.querySelector(".btn.danger").textContent = kind === "city"
      ? (texts.miniapp_settings_reset_city_label_text || "")
      : (texts.miniapp_settings_reset_default_label_text || "");
    resetConfirm.querySelector(".btn.ghost").textContent = texts.miniapp_settings_batch_discard_text || "";
    if (anchor) anchor.after(resetConfirm);
    resetConfirm.open();
    if (resetConfirm.scrollIntoView) resetConfirm.scrollIntoView({ block: "center" });
  }

  function revealPreview(row, text) {
    if (!row || !row.el || !row.el._previewBody) return;
    row.el._previewBody.textContent = text || "";
    if (row.el._previewPanel) row.el._previewPanel.classList.remove("hidden");
  }

  function queueReset(item, shown) {
    resetConfirm.close();
    pending.set(item.key, null);
    fileNames.delete(item.key);
    pendingResetKind.set(item.key, "default");
    const text = shown == null ? defaultDisplayText(item) : String(shown);
    delegateShownText.set(item.key, text);
    if (item.delegate_preview) markDelegateShown(item.key, null, text);
    const row = repaintRow({ ...item, value: null, raw: item.raw, display: text, is_default: true });
    revealPreview(row, text);
    updateBatchBar();
  }

  function queueCityReset(item, shown) {
    resetConfirm.close();
    pending.set(item.key, null);
    fileNames.delete(item.key);
    pendingResetKind.set(item.key, "city");
    const text = shown == null ? "" : String(shown);
    delegateShownText.set(item.key, text);
    if (item.delegate_preview) markDelegateShown(item.key, null, text);
    const row = repaintRow({
      ...item, value: null, raw: item.raw, is_city_override: false, display: text,
    });
    revealPreview(row, text);
    updateBatchBar();
  }

  // Ключи с плейсхолдерами в тексте/дефолте — тот же список, что HTML/шаблонные ключи бота
  // (item.html), плюс любой текст, где встречается «{слово}» в подсказке/значении/дефолте.
  const PLACEHOLDER_RE = /\{[a-z_]+\}/;
  function hasPlaceholder(item) {
    const hay = `${item.display || ""} ${item.default == null ? "" : item.default} ${item.help || ""}`;
    return item.type !== "toggle" && (PLACEHOLDER_RE.test(hay) || Boolean(item.html));
  }

  function buildPreviewButton(item) {
    const heading = h("p", { class: "label-role", text: texts.miniapp_settings_preview_heading_text || "" });
    const body = h("p", {});
    const panel = h("div", { class: "settings-preview hidden" }, heading, body);
    let busy = false;
    const btn = h("button", {
      class: "btn ghost", type: "button", "aria-label": item.label,
      onClick: async () => {
        if (busy) return;
        busy = true;
        try {
          const current = pending.has(item.key) ? pending.get(item.key) : item.value;
          const q = current == null
            ? `key=${encodeURIComponent(item.key)}&after_reset=1`
            : `key=${encodeURIComponent(item.base_key)}&value=${encodeURIComponent(toBatchValue(current) || "")}`;
          const resp = await api(`/admin/settings/preview?${q}`);
          body.textContent = resp.text || "";
          panel.classList.remove("hidden");
        } catch (err) {
          if (!isAuthError(err)) showToast(errorText(err, texts.miniapp_settings_error_toast_text || ""), "warn");
        } finally {
          busy = false;
        }
      },
    }, icon("eye"), h("span", { text: texts.miniapp_settings_preview_button_text || "" }));
    return { btn, panel, body };
  }

  function applyActions(el, item) {
    el._actions.replaceChildren();
    const locked = item.editable === false;
    const isComposite = item.key !== item.base_key;
    const buttons = [];
    if (!isComposite && item.is_default === false && !locked) {
      buttons.push(h("button", {
        class: "btn ghost", type: "button", "aria-label": item.label,
        onClick: () => openResetConfirm(item, "default", el),
      }, icon("rotate-ccw"), h("span", { text: texts.miniapp_settings_reset_default_label_text || "" })));
    }
    if (isComposite && item.is_city_override && !locked) {
      buttons.push(h("button", {
        class: "btn ghost", type: "button", "aria-label": item.label,
        onClick: () => openResetConfirm(item, "city", el),
      }, icon("rotate-ccw"), h("span", { text: texts.miniapp_settings_reset_city_label_text || "" })));
    }
    let previewPanel = null;
    if ((hasPlaceholder(item) || item.delegate_preview) && !locked) {
      const preview = buildPreviewButton(item);
      buttons.push(preview.btn);
      previewPanel = preview.panel;
      el._previewBody = preview.body;
      el._previewPanel = preview.panel;
    }
    if (buttons.length) {
      el._actions.append(...buttons);
      el._actions.classList.remove("hidden");
    } else {
      el._actions.classList.add("hidden");
    }
    if (previewPanel) el.append(previewPanel);
  }

  // ── плавающая панель «Сохранить N изменений» (D-08) — N считает ВСЕ несохранённые правки
  // сессии (модульный pending), не только правки текущего раздела (докстринг файла). ────────
  const batchBtnText = h("span", {});
  const batchBtn = h("button", { class: "btn", type: "button", onClick: () => openDiffDialog() }, batchBtnText);
  const batchDiscard = h("button", { class: "btn ghost", type: "button", onClick: () => discardPending() });
  const batchBar = h("div", { class: "settings-batch-bar off" }, batchBtn, batchDiscard);
  const batchSpacer = h("div", { class: "settings-batch-spacer hidden" });
  root.append(batchSpacer, batchBar);

  function updateBatchBar() {
    const entries = [];
    const items = {};
    const seen = {};
    for (const [key, value] of pending) {
      entries.push({ key, value });
      items[key] = originalItems.get(key) || null;
      if (delegateShownStamp.has(key)) seen[key] = delegateShownStamp.get(key);
    }
    const bar = saveBarState(entries, items, seen);
    const failed = entries.some((entry) => delegatePreviewFailed.has(entry.key));
    batchBtnText.textContent = formatCount(texts.miniapp_settings_batch_bar_text || "", entries.length);
    batchBtn.classList.toggle("hidden", !bar.visible);
    batchDiscard.textContent = texts.miniapp_settings_batch_discard_text || "";
    const show = bar.visible || failed;
    batchBar.classList.toggle("off", !show);
    batchSpacer.classList.toggle("hidden", !show);
    repaintMatrixCells();
    scheduleThemePreviewRefresh();
  }

  // Значение ячейки матрицы прямо сейчас (черновик, если есть, иначе последнее подтверждённое
  // сервером) — та же формула, что withPendingOverride() для обычных строк, без пересборки
  // всего item.
  function matrixCellValue(key) {
    if (pending.has(key)) return pending.get(key);
    const original = originalItems.get(key);
    return original ? original.value : null;
  }

  function repaintMatrixCells() {
    for (const [key, paint] of matrixCellPaint) paint(matrixCellValue(key));
  }

  // ── превью оформления (quick 260904-8o3 Task 3, E5/E6): группа, помеченную сервером
  // (group.theme_preview — решение «где рисовать» принимает сервер, тот же приём, что
  // group.matrix), несёт собственную мини-плиту, которая обновляется по pending БЕЗ похода на
  // «Сохранить». Единственная такая группа на странице раздела — themePreviewPlate хранит её
  // DOM-узел; ключи темы во фронте не перечисляются вторым списком — берутся из
  // group.items той же группы (сервер уже отфильтровал их через web_theme.THEME_KEYS). ────────
  let themePreviewGroupItems = null; // group.items текущей theme_preview-группы (или null)
  let themePreviewPlate = null;
  let themePreviewHeader = null;
  let themePreviewStatus = null;
  let themePreviewRetry = null;
  let themePreviewTimer = null;
  let themePreviewVars = null;
  let themePreviewActive = true;

  const themeObserver = typeof MutationObserver === "undefined" ? null : new MutationObserver(() => applyThemePreviewVars(themePreviewVars));
  themeObserver?.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
  const themeRequest = createThemePreviewRequest(
    (changes) => api("/admin/theme/preview", { method: "POST", body: { changes } }),
    (resp) => {
      themePreviewVars = resp.vars;
      applyThemePreviewVars(resp.vars);
      paintThemePreviewHeader();
      themePreviewPlate.style.visibility = "";
      themePreviewHeader.style.visibility = "";
      themePreviewStatus.textContent = "";
      themePreviewRetry.hidden = true;
      themePreviewRetry.disabled = false;
    },
    () => {
      themePreviewStatus.textContent = screenText("load_error");
      themePreviewRetry.hidden = false;
      themePreviewRetry.disabled = false;
    },
  );
  stopThemePreview = () => {
    themePreviewActive = false;
    themeRequest.dispose();
    clearTimeout(themePreviewTimer);
    themeObserver?.disconnect();
  };

  function paintThemePreviewHeader() {
    if (!themePreviewHeader || !themePreviewGroupItems) return;
    const preset = themePreviewGroupItems.find((item) => item.base_key === "miniapp_theme_preset");
    const value = preset && (pending.has(preset.key) ? pending.get(preset.key) : (originalItems.get(preset.key) || preset).value);
    const source = document.querySelector(".app-header .event-name");
    const eventName = pending.has("event_name") ? pending.get("event_name") : (originalItems.get("event_name")?.value ?? source?.getAttribute("aria-label") ?? source?.textContent ?? "");
    const branded = value === "youlead" && String(eventName || "").trim().toLowerCase() === "youlead 27";
    themePreviewHeader.classList.toggle("app-header--youlead", branded);
    const name = h("div", { class: "event-name" });
    if (branded) {
      name.setAttribute("aria-label", String(eventName).trim());
      name.append(h("span", { text: "YouLead" }), h("span", { class: "event-year", text: "27" }));
    } else {
      name.textContent = eventName || "";
    }
    themePreviewHeader.replaceChildren(name);
    themePreviewHeader.hidden = !eventName;
  }

  function buildThemePreviewBlock(group) {
    themePreviewGroupItems = group.items;
    themePreviewHeader = h("div", { class: "app-header settings-theme-preview-header" });
    themePreviewPlate = h("section", { class: "plate plate--hub plate--preview", "aria-hidden": "true" });
    themePreviewStatus = h("p", { role: "status" });
    themePreviewRetry = h("button", { class: "btn ghost", type: "button", onClick: () => scheduleThemePreviewRefresh(), text: screenText("retry") });
    themePreviewRetry.hidden = true;
    paintThemePreviewHeader();
    return h("div", { class: "settings-theme-preview" },
      h("p", { class: "label-role", text: texts.miniapp_settings_theme_preview_heading_text || "" }),
      themePreviewHeader,
      themePreviewPlate,
      themePreviewStatus,
      themePreviewRetry,
    );
  }

  function applyThemePreviewVars(vars) {
    if (!themePreviewPlate || !vars) return;
    const dark = document.documentElement.dataset.theme === "dark";
    for (const target of [themePreviewPlate, themePreviewHeader]) {
      for (const name of Array.from(target.style)) if (name.startsWith("--")) target.style.removeProperty(name);
      for (const [name, value] of Object.entries({ ...(vars.light || {}), ...(dark ? vars.dark || {} : {}) })) {
        target.style.setProperty(name, value);
      }
    }
  }

  async function refreshThemePreview(generation) {
    if (!themePreviewGroupItems || !themePreviewActive) return;
    // group.items несёт ВСЕ ключи группы "miniapp" (оформление вперемешку с обычными
    // текстами) — item.theme_key (сервер, _item_for) отделяет ключи оформления БЕЗ второго
    // списка во фронте; иначе черновик неродственной текстовой настройки в той же группе
    // ушёл бы в theme/preview, получил 403 not_editable и увёл весь экран в «нет доступа»
    // (api.js::authErrorHandler реагирует на любой 403).
    const changes = themePreviewGroupItems
      .filter((item) => item.theme_key && pending.has(item.key))
      .map((item) => ({ key: item.key, value: toBatchValue(pending.get(item.key)) }));
    await themeRequest.run(generation, changes);
  }

  function scheduleThemePreviewRefresh() {
    if (!themePreviewGroupItems) return;
    const generation = themeRequest.invalidate();
    themePreviewPlate.style.visibility = "hidden";
    themePreviewHeader.style.visibility = "hidden";
    themePreviewStatus.textContent = "";
    themePreviewRetry.disabled = true;
    if (themePreviewTimer) clearTimeout(themePreviewTimer);
    themePreviewTimer = setTimeout(() => refreshThemePreview(generation), 200);
  }

  function discardPending() {
    if (busyBatch) return;
    for (const key of pending.keys()) {
      const original = originalItems.get(key);
      if (original) repaintRow(original);
      clearDelegateShown(key);
    }
    pending.clear();
    fileNames.clear();
    updateBatchBar();
  }

  // ── диалог diff (WEB-SET-03, D-08/D-09) — переиспользует .sheet-backdrop/.sheet (тот же
  // компонент, что «Ещё» app.js::openOverflowSheet). Порядок пунктов: обычные → опасные →
  // needs_confirm (Sheets) → stale, единым списком. Может показать правки С ДРУГИХ разделов
  // (originalItems накоплен по всем посещённым разделам сессии — см. докстринг файла). ──────
  const diffHeading = h("h2", {});
  const diffList = h("div", { class: "settings-diff" });
  const diffConfirmBtn = h("button", { class: "btn", type: "button", onClick: () => submitDiff() });
  const diffCancelBtn = h("button", { class: "btn ghost", type: "button", onClick: () => closeDiffDialog() });
  const diffSheet = h(
    "div", { class: "sheet settings-diff-sheet", role: "dialog", "aria-modal": "true", tabindex: "-1" },
    diffHeading, diffList, h("div", { class: "task-actions" }, diffConfirmBtn, diffCancelBtn),
  );
  const diffBackdrop = h("div", { class: "sheet-backdrop hidden" }, diffSheet);
  diffBackdrop.addEventListener("click", (e) => { if (e.target === diffBackdrop) closeDiffDialog(); });
  root.append(diffBackdrop);

  let confirmedKeys = new Set();
  const needsConfirmState = new Map(); // key -> текст сервера
  const staleState = new Map(); // key -> {raw, value}
  let batchErrors = new Map(); // key -> текст ошибки
  const delegatePreview = new Map(); // key -> {was, will}: текст глазами делегата
  let delegatePreviewGen = 0;

  function onDiffKeydown(e) {
    if (e.key === "Escape") closeDiffDialog();
  }

  function diffCategoryFor(item) {
    return item && item.dangerous && item.confirm_text ? "dangerous" : "ordinary";
  }

  function openDiffDialog() {
    if (!pending.size) return;
    confirmedKeys = new Set(
      [...pending.keys()].filter((key) => diffCategoryFor(originalItems.get(key)) === "dangerous"),
    );
    needsConfirmState.clear();
    staleState.clear();
    batchErrors = new Map();
    delegatePreview.clear();
    const previewGen = ++delegatePreviewGen;
    renderDiffList();
    diffBackdrop.classList.remove("hidden");
    document.addEventListener("keydown", onDiffKeydown);
    diffSheet.focus();
    fillDelegatePreviews(previewGen);
  }

  function delegatePreviewText(item, value) {
    if (value == null) return item.default == null ? "" : String(item.default);
    return String(toBatchValue(value) ?? "");
  }

  function delegateWillQuery(item, value) {
    // Сброс ещё не записан. Городской ключ оставляет общий текст, общий — заводской.
    if (value == null) {
      return `/admin/settings/preview?key=${encodeURIComponent(item.key)}&after_reset=1`;
    }
    return `/admin/settings/preview?key=${encodeURIComponent(item.base_key)}&value=${encodeURIComponent(delegatePreviewText(item, value))}`;
  }

  async function loadDelegatePreview(key, item, value, gen) {
    // Своей строки нет — делегат уже читает value (бесплатный текст при выключенной оплате),
    // а не дефолт реестра из item.default.
    const oldSource = item.raw != null ? item.raw : item.value;
    const oldText = oldSource == null ? "" : String(oldSource);
    const wasQuery = `/admin/settings/preview?key=${encodeURIComponent(item.base_key)}&value=${encodeURIComponent(oldText)}`;
    try {
      const [wasResp, willResp] = await Promise.all([
        api(wasQuery),
        api(delegateWillQuery(item, value)),
      ]);
      if (gen !== delegatePreviewGen) return;
      delegatePreview.set(key, { was: wasResp.text || "", will: willResp.text || "" });
    } catch (err) {
      if (gen !== delegatePreviewGen || isAuthError(err)) return;
      delegatePreview.set(key, {
        was: item.display || "",
        will: humanDisplayValue(item, value, fileNames),
      });
    }
  }

  async function fillDelegatePreviews(gen) {
    const jobs = [];
    for (const [key, value] of pending) {
      const item = originalItems.get(key);
      if (!item || !item.delegate_preview) continue;
      jobs.push(loadDelegatePreview(key, item, value, gen));
    }
    if (!jobs.length) return;
    await Promise.all(jobs);
    if (gen !== delegatePreviewGen || diffBackdrop.classList.contains("hidden")) return;
    renderDiffList();
  }

  function closeDiffDialog() {
    diffBackdrop.classList.add("hidden");
    document.removeEventListener("keydown", onDiffKeydown);
  }
  activeDiffCleanup = () => document.removeEventListener("keydown", onDiffKeydown);

  function delegatePreviewMissing() {
    for (const key of pending.keys()) {
      const item = originalItems.get(key);
      if (item && item.delegate_preview && !delegatePreview.has(key)) return true;
    }
    return false;
  }

  function setDiffBusy(busy) {
    diffConfirmBtn.disabled = busy || delegatePreviewMissing();
    diffCancelBtn.disabled = busy;
    diffList.querySelectorAll("button").forEach((b) => { b.disabled = busy; });
  }

  function buildOrdinaryDiffRow(key, item, value) {
    const category = diffCategoryFor(item);
    const row = h("div", { class: `settings-diff-row${category === "dangerous" ? " dangerous" : ""}` });
    const preview = item.delegate_preview ? delegatePreview.get(key) : null;
    const wasText = preview ? preview.was : (item.delegate_preview ? "" : (item.display || ""));
    const willText = preview ? preview.will : (item.delegate_preview ? "" : humanDisplayValue(item, value, fileNames));
    row.append(
      h("p", { class: "settings-diff-label", text: item.label }),
      h("p", { class: "settings-diff-was" }, `${texts.miniapp_settings_diff_was_label_text || ""}: ${wasText}`),
      h("p", { class: "settings-diff-will" },
        `${texts.miniapp_settings_diff_will_label_text || ""}: `,
        h("span", { class: "settings-diff-value", text: willText }),
      ),
    );
    if (category === "dangerous") {
      row.append(h("p", { class: "settings-diff-note" }, icon("alert-triangle"), h("span", { text: item.confirm_text || "" })));
    }
    const err = batchErrors.get(key);
    if (err) row.append(h("p", { class: "settings-diff-note" }, icon("alert-triangle"), h("span", { text: err })));
    return row;
  }

  function buildNeedsConfirmRow(item, text) {
    return h("div", { class: "settings-diff-row dangerous" },
      h("p", { class: "settings-diff-label", text: item.label }),
      h("p", { class: "settings-diff-note" }, icon("alert-triangle"), h("span", { text })),
    );
  }

  function buildStaleRow(key, item, info) {
    return h("div", { class: "settings-diff-row stale" },
      h("p", { class: "settings-diff-label", text: item.label }),
      h("p", { class: "settings-diff-note" }, icon("alert-triangle"), h("span", { text: texts.miniapp_settings_stale_badge_text || "" })),
      h("p", { class: "settings-diff-was", text: (texts.miniapp_settings_stale_current_value_text || "").replace("{value}", info.value == null ? "" : String(info.value)) }),
      h("div", { class: "task-actions" },
        h("button", { class: "btn secondary", type: "button", text: texts.miniapp_settings_stale_overwrite_label_text || "", onClick: () => resolveStale(key, "overwrite") }),
        h("button", { class: "btn ghost", type: "button", text: texts.miniapp_settings_stale_keep_label_text || "", onClick: () => resolveStale(key, "keep") }),
      ),
    );
  }

  function resolveStale(key, choice) {
    const info = staleState.get(key) || {};
    staleState.delete(key);
    if (choice === "overwrite") {
      confirmedKeys.add(key);
    } else {
      pending.delete(key);
      fileNames.delete(key);
      clearDelegateShown(key);
      const original = originalItems.get(key) || {};
      const has = (name) => Object.prototype.hasOwnProperty.call(info, name);
      const fresh = {
        ...original,
        raw: has("shown_raw") ? info.shown_raw : info.raw,
        local_raw: has("local_raw") ? info.local_raw : info.raw,
        value: info.value,
        display: has("display")
          ? (info.display == null ? "" : String(info.display))
          : (info.value == null ? "" : String(info.value)),
        is_default: has("is_default") ? info.is_default : info.raw == null,
      };
      if (has("is_city_override")) fresh.is_city_override = info.is_city_override;
      repaintRow(fresh);
      setOriginal(fresh);
      updateBatchBar();
    }
    if (!pending.size) { closeDiffDialog(); return; }
    renderDiffList();
  }

  function renderDiffList() {
    diffHeading.textContent = texts.miniapp_settings_diff_heading_text || "";
    const rows = [];
    for (const [key, value] of pending) {
      if (needsConfirmState.has(key) || staleState.has(key)) continue;
      rows.push(buildOrdinaryDiffRow(key, originalItems.get(key), value));
    }
    for (const [key, text] of needsConfirmState) rows.push(buildNeedsConfirmRow(originalItems.get(key), text));
    for (const [key, info] of staleState) rows.push(buildStaleRow(key, originalItems.get(key), info));
    diffList.replaceChildren(...rows);

    const hasWarn = [...pending.keys()].some((k) => diffCategoryFor(originalItems.get(k)) === "dangerous")
      || needsConfirmState.size > 0 || staleState.size > 0;
    diffConfirmBtn.textContent = hasWarn
      ? (texts.miniapp_settings_diff_confirm_dangerous_cta_text || "")
      : (texts.miniapp_settings_diff_confirm_cta_text || "");
    diffCancelBtn.textContent = texts.miniapp_settings_batch_discard_text || "";
    if (!busyBatch) setDiffBusy(false);
  }

  async function submitDiff() {
    if (busyBatch || !pending.size) return;
    busyBatch = true;
    batchBar.classList.add("busy");
    setDiffBusy(true);
    try {
      const changes = [...pending.entries()].map(([key, value]) => ({ key, value: toBatchValue(value) }));
      const base = {};
      for (const key of pending.keys()) base[key] = batchBase(originalItems.get(key));
      const resp = await api("/admin/settings/batch", {
        method: "POST", body: batchRequest(payload.assignment_version, changes, base, [...confirmedKeys]),
      });

      batchErrors = new Map(Object.entries(resp.errors || {}));
      for (const [key, text] of batchErrors) {
        const row = itemIndex.get(key);
        if (row) setFieldState(row.el, "error", { text });
      }

      needsConfirmState.clear();
      for (const entry of resp.needs_confirm || []) {
        needsConfirmState.set(entry.key, entry.text);
        confirmedKeys.add(entry.key);
      }

      staleState.clear();
      for (const entry of resp.stale || []) staleState.set(entry.key, entry);

      if (batchErrors.size || needsConfirmState.size || staleState.size) {
        renderDiffList();
        return;
      }

      for (const key of resp.saved || []) {
        // D-17 Task 3: трек-композиты (reg_q_X__party/__short) не приходят в resp.items
        // (сервер их пропускает — у них нет item_spec-обёртки, миниапп/routers/settings.py::
        // settings_batch), матрица красит ячейку сама сохранённым значением ДО того, как
        // pending его забудет — иначе после сохранения ячейка откатилась бы к значению,
        // которое видела ДО этой правки (matrixCellValue() читает pending, потом originalItems).
        if (matrixCellPaint.has(key)) {
          const prevOriginal = originalItems.get(key) || { key, base_key: key };
          originalItems.set(key, {
            ...prevOriginal, value: pending.get(key), raw: pending.get(key),
            local_raw: pending.get(key), is_default: false,
          });
        }
        pending.delete(key);
        fileNames.delete(key);
        clearDelegateShown(key);
      }
      for (const item of resp.items || []) { repaintRow(item); setOriginal(item); }
      updateBatchBar();
      closeDiffDialog();
      haptic("success");
      if (resp.notice) showToast(resp.notice, "warn");
      else showToast(texts.miniapp_settings_saved_toast_text || "", "success");
    } catch (err) {
      // 500 partial_save: часть ключей уже записана — они не должны висеть «несохранёнными».
      const savedKeys = (err && err.payload && err.payload.saved) || [];
      if (savedKeys.length) {
        for (const key of savedKeys) {
          pending.delete(key);
          fileNames.delete(key);
          clearDelegateShown(key);
        }
        updateBatchBar();
        renderDiffList();
      }
      if (!isAuthError(err)) showToast(errorText(err, texts.miniapp_settings_error_toast_text || ""), "warn");
    } finally {
      busyBatch = false;
      batchBar.classList.remove("busy");
      setDiffBusy(false);
    }
  }

  // Чипы подстановок под текстовым полем. Подпись кнопки — label с сервера, в текст
  // вставляется {token}. Тот же input-слушатель field(), что у ручного набора, пишет pending.
  function insertPlaceholderToken(control, token) {
    const piece = `{${token}}`;
    const hasCaret = typeof control.selectionStart === "number";
    const start = hasCaret ? control.selectionStart : control.value.length;
    const end = hasCaret && typeof control.selectionEnd === "number" ? control.selectionEnd : start;
    const next = control.value.slice(0, start) + piece + control.value.slice(end);
    control.value = next;
    const caret = start + piece.length;
    control.focus();
    if (typeof control.setSelectionRange === "function") control.setSelectionRange(caret, caret);
    control.dispatchEvent(new Event("input", { bubbles: true }));
  }

  function mountPlaceholderChips(el, item) {
    if (item.editable === false) return;
    const chips = (item.placeholders || []).filter((chip) => chip && chip.token && chip.label);
    if (!chips.length) return;
    const control = el._nodes && el._nodes.control;
    if (!control || (control.tagName !== "INPUT" && control.tagName !== "TEXTAREA")) return;
    const row = h("div", { class: "chips settings-placeholder-chips" });
    for (const chip of chips) {
      row.append(h("button", {
        type: "button",
        class: "chip-pick",
        onMouseDown: (event) => event.preventDefault(),
        onClick: () => insertPlaceholderToken(control, chip.token),
      }, chip.label));
    }
    control.after(row);
  }

  // ── строка настройки: field() из form.js + маркер состояния. ────────────────────────────
  function buildRow(rawItem) {
    const item = withPendingOverride(rawItem);
    const spec = settingSpec(item);
    const formManagerSwitch = (code === "form" || code === "row-questions") && FORM_MANAGER_KEYS.has(item.base_key);
    if (formManagerSwitch) {
      const name = item.base_key === FORM_MANAGER_MASTER_KEY
        ? "master" : FORM_MANAGER_ROWS.find((row) => row.key === item.base_key).text;
      spec.label = formV2Text(`mgr_${name}_label`);
      spec.help = formV2Text(`mgr_${name}_hint`);
    }
    const el = field(h, spec, item.value, (v) => onFieldChange(rawItem, el, v, formManagerSwitch));
    el.classList.add("settings-row");
    el.dataset.key = item.key;

    const markerState = markerFor(item, texts);
    const marker = markerState.overrideLabels?.length
      ? h("button", { type: "button", class: "chip field-state", onClick: () => toggleOverrideList(el) })
      : h("span", { class: "chip field-state" });
    // D-17 Task 2 (владелец 03.09, «отступы кривые») — у тумблера (toggle И enum on/off,
    // D-17 Task 1) label скрыт (form.js::field), маркер в ЕГО пустом label-row повисал бы
    // орфанной строкой над тумблером. control тумблера (form.js::toggleControl) — САМ
    // `<button class="flat-row">` (D-08 клик по всей строке) — вложить туда ещё один
    // `<button>` (маркер) нельзя (HTML не допускает button-в-button, всплытие клика сломало бы
    // тумблер); вместо этого заворачиваем control+маркер СОСЕДЯМИ в один флекс-ряд — визуально
    // одна строка, кнопки остаются на одном уровне вложенности (app.css::.settings-row-toggle).
    const isToggleControl = spec.type === "toggle" && el._nodes.control instanceof HTMLElement
      && el._nodes.control.classList.contains("flat-row");
    if (isToggleControl) {
      const line = h("div", { class: "settings-row-toggle-line" });
      el._nodes.control.replaceWith(line);
      line.append(el._nodes.control, marker);
      el.classList.add("settings-row-toggle");
    } else {
      const labelRow = el._nodes.label ? el._nodes.label.parentElement : null;
      if (labelRow) labelRow.append(marker);
    }
    el._marker = marker;

    const overrideList = h("p", { class: "label-role hidden" });
    el.append(overrideList);
    el._overrideList = overrideList;

    const actions = h("div", { class: "field-actions hidden" });
    el.append(actions);
    el._actions = actions;

    if (item.editable === false) setFieldState(el, "disabled");
    applyMarker(el, markerState);
    applyActions(el, rawItem);
    mountPlaceholderChips(el, item);
    paintHighlight(el, spec);
    return { item: rawItem, el };
  }

  function toggleOverrideList(el) {
    if (!el._overrideLabelsText) return;
    el._overrideList.classList.toggle("hidden");
  }

  function applyMarker(el, m) {
    el._marker.className = `chip field-state ${m.cls}`;
    el._marker.textContent = m.text;
    if (m.overrideLabels && m.overrideLabels.length) {
      el._overrideLabelsText = (texts.miniapp_settings_city_override_list_text || "").replace("{cities}", m.overrideLabels.join(", "));
      el._overrideList.textContent = el._overrideLabelsText;
    } else {
      el._overrideLabelsText = null;
      el._overrideList.classList.add("hidden");
      el._overrideList.textContent = "";
    }
  }

  function paintHighlight(el, item) {
    // D-17 Task 1: el.dataset.type — ОТРИСОВАННЫЙ тип (form.js::field ставит его из spec.type),
    // не сырой item.type реестра — у enum on/off (D-17) они расходятся (сервер отдаёт "enum",
    // рисуется тумблером), а title, который нужно перекрасить, живёт внутри .flat-row именно
    // у отрисованного тумблера.
    if (el.dataset.type === "toggle") {
      const titleEl = el._nodes.control && el._nodes.control.querySelector
        ? el._nodes.control.querySelector(".flat-row-title")
        : null;
      if (titleEl) titleEl.replaceChildren(...highlightMatch(h, item.label, []));
    } else if (el._nodes.label) {
      el._nodes.label.replaceChildren(...highlightMatch(h, item.label, []));
    }
    if (el._nodes.help) {
      el._nodes.help.replaceChildren(...highlightMatch(h, item.help || "", []));
    }
  }

  // Точечная перерисовка одной строки СВЕЖИМ item (после сохранения/отмены/stale-«оставить
  // как в боте») — заменяет DOM-узел строки, не трогая соседей. Если ключ принадлежит
  // ДРУГОМУ разделу (не показан на этой странице), itemIndex не находит prev — новый узел
  // просто не на что заменить, вызывающий код это переживает (см. resolveStale/submitDiff).
  function repaintRow(item) {
    const prev = itemIndex.get(item.key);
    const row = buildRow(item);
    itemIndex.set(item.key, row);
    if (prev && prev.el && prev.el.parentNode) prev.el.replaceWith(row.el);
    return row;
  }

  // Возврат правки к исходному значению (E-настройки, quick 260904-de4) — снимает ключ из
  // pending вместо того, чтобы держать «правку», которая на самом деле ничего не меняет:
  // счётчик «Сохранить N изменений» иначе рос бы и не убывал при обратном клике. Сравнение —
  // строкой с нормализацией null/"" (черновик из контрола и исходное значение реестра бывают
  // разных типов — "" против null, число против строки).
  const previewTimers = new Map();
  function clearPreviewTimers() {
    for (const timer of previewTimers.values()) clearTimeout(timer);
    previewTimers.clear();
  }
  stopDelegatePreview = clearPreviewTimers;

  function scheduleDelegateFieldPreview(key) {
    const item = originalItems.get(key);
    if (!item || !item.delegate_preview || !pending.has(key)) return;
    const value = pending.get(key);
    const stamp = delegateStamp(value);
    if (delegateShownStamp.get(key) === stamp) return;
    const prev = previewTimers.get(key);
    if (prev) clearTimeout(prev);
    delegatePreviewFailed.delete(key);
    previewTimers.set(key, setTimeout(() => { paintDelegateFieldPreview(key, stamp); }, 300));
  }

  async function paintDelegateFieldPreview(key, stamp) {
    previewTimers.delete(key);
    const item = originalItems.get(key);
    if (!item || !pending.has(key) || delegateStamp(pending.get(key)) !== stamp) return;
    const value = pending.get(key);
    try {
      const resp = await api(delegateWillQuery(item, value));
      if (!pending.has(key) || delegateStamp(pending.get(key)) !== stamp) return;
      const text = resp.text || "";
      revealPreview(itemIndex.get(key), text);
      markDelegateShown(key, value, text);
      updateBatchBar();
    } catch (err) {
      if (!pending.has(key) || delegateStamp(pending.get(key)) !== stamp) return;
      delegatePreviewFailed.add(key);
      updateBatchBar();
      if (!isAuthError(err)) showToast(errorText(err, texts.miniapp_settings_error_toast_text || ""), "warn");
    }
  }

  function setPending(key, value) {
    const original = originalItems.get(key);
    const originalValue = original ? original.value : null;
    const norm = (v) => {
      if (original?.type === "toggle" && typeof v === "boolean") return v ? "on" : "off";
      return v == null ? "" : String(v);
    };
    if (pendingResetKind.has(key) && delegateShownText.has(key) && norm(value) === norm(delegateShownText.get(key))) {
      pending.set(key, null);
      updateBatchBar();
      return;
    }
    pendingResetKind.delete(key);
    if (norm(value) === norm(originalValue)) {
      pending.delete(key);
      clearDelegateShown(key);
    } else {
      pending.set(key, value);
      if (delegateShownStamp.get(key) !== delegateStamp(value)) clearDelegateShown(key);
    }
    updateBatchBar();
    if (pending.has(key) && original && original.delegate_preview) scheduleDelegateFieldPreview(key);
  }

  function onFieldChange(item, el, value, formManagerSwitch) {
    if (item.type === "toggle" || formManagerSwitch) {
      // toggleControl(form.js) уже отдаёт СЛЕДУЮЩЕЕ значение ("on"/"off"), не текущее —
      // сохраняется сразу (D-08); опасное направление сначала подтверждается.
      if (item.confirm_text) openDangerToggleConfirm(item, el, value);
      else saveToggle(item, el, value);
      return;
    }
    if ((item.type === "photo" || item.type === "file") && typeof File !== "undefined" && value instanceof File) {
      handleFileUpload(item, el, value);
      return;
    }
    setPending(item.key, value);
  }

  // ── фото/файл: тот же staff-путь POST /app/api/uploads, что резюме делегата. ─────────────
  let uploadLimitsPromise = null;
  function getUploadLimits() {
    if (!uploadLimitsPromise) uploadLimitsPromise = api("/uploads/limits").catch(() => ({}));
    return uploadLimitsPromise;
  }

  const IMAGE_EXT_RE = /\.(jpe?g|png|webp)$/i;

  async function handleFileUpload(item, el, original) {
    if (item.type === "photo" && !(original.type || "").startsWith("image/") && !IMAGE_EXT_RE.test(original.name || "")) {
      setFieldState(el, "error", { text: texts.miniapp_settings_upload_wrong_type_text || "" });
      return;
    }
    // Фото-ключ ужимается на телефоне (photo_shrink.js, потолок 2560 — столько Telegram и
    // так хранит у фото), файл-ключ уходит как есть. Лимит — у того, что реально уйдёт.
    setFieldState(el, "uploading", { text: "" });
    const file = item.type === "photo" ? await shrinkPhoto(original, { maxSide: MAX_SIDE_ASSET }) : original;
    const limits = await getUploadLimits();
    if (limits.max_bytes && file.size > limits.max_bytes) {
      setFieldState(el, "error", { text: texts.miniapp_settings_upload_413_text || "" });
      return;
    }
    try {
      const form = new FormData();
      form.append("file", file, file.name);
      // Quick 260904-8o3 Task 2 (E3): контекст загрузки — явно от клиента (не по правам
      // менеджера, submissions.py::upload_part), иначе менеджер-делегат получает подпись
      // «копия сдачи» вместо подписи ассета оформления.
      const res = await api("/uploads?target=settings_asset", { method: "POST", form });
      fileNames.set(item.key, original.name);
      pending.set(item.key, res.content);
      updateBatchBar();
      setFieldState(el, "default");
    } catch (err) {
      if (isAuthError(err)) {
        setFieldState(el, "default");
        return;
      }
      let text = texts.miniapp_settings_error_toast_text || "";
      if (err && err.status === 413) text = texts.miniapp_settings_upload_413_text || "";
      else if (!err || typeof err.status !== "number") text = texts.miniapp_settings_upload_offline_text || "";
      else text = errorText(err, text);
      setFieldState(el, "error", { text });
    }
  }

  // ── тумблер: один POST batch из одного изменения (D-08). ────────────────────────────────
  async function saveToggle(item, el, nextValue) {
    if (busyToggle) return;
    busyToggle = true;
    dangerConfirm.close();
    const wasDangerous = Boolean(item.confirm_text);
    try {
      const resp = await api("/admin/settings/batch", { method: "POST", body: batchRequest(payload.assignment_version,
        [{ key: item.key, value: nextValue }],
        { [item.key]: batchBase(item) },
        wasDangerous ? [item.key] : [],
      ) });
      if (resp.errors && resp.errors[item.key]) {
        if (el._nodes.control && el._nodes.control.paint) el._nodes.control.paint(item.value);
        setFieldState(el, "error", { text: resp.errors[item.key] });
        return;
      }
      // Task 260915-skg (P6): «изменено в другом месте»/требует подтверждения по СВОЕМУ ключу
      // — штатный исход batch (miniapp/routers/settings.py: stale — :671, needs_confirm), не
      // повод перечитывать весь реестр. Строка красит своё состояние текстом из реестра,
      // тумблер остаётся кликабельным следующим тапом (менеджер решает сам, что делать).
      const staleEntry = (resp.stale || []).find((e) => e.key === item.key);
      if (staleEntry) {
        if (el._nodes.control && el._nodes.control.paint) el._nodes.control.paint(item.value);
        setFieldState(el, "updated-in-chat", { text: texts.miniapp_settings_stale_badge_text || "" });
        showToast(texts.miniapp_settings_stale_badge_text || "", "warn");
        return;
      }
      const needsConfirmEntry = (resp.needs_confirm || []).find((e) => e.key === item.key);
      if (needsConfirmEntry) {
        if (el._nodes.control && el._nodes.control.paint) el._nodes.control.paint(item.value);
        const text = needsConfirmEntry.text || texts.miniapp_settings_sheets_needs_confirm_text || "";
        setFieldState(el, "updated-in-chat", { text });
        showToast(text, "warn");
        return;
      }
      if (resp.saved && resp.saved.includes(item.key)) {
        if (resp.items && resp.items[0]) {
          const row = repaintRow(resp.items[0]); setOriginal(resp.items[0]);
          row.el.classList.add("is-flash");
          setTimeout(() => row.el.classList.remove("is-flash"), 400);
        } else {
          // Task 260915-skg (P6): ключ сохранён, но сервер сознательно не прислал item (тот
          // же приём, что submitDiff уже делает для трек-композитов, 916-921) — красим строку
          // известным значением сами, без похода за всем реестром.
          const prevOriginal = originalItems.get(item.key) || { key: item.key, base_key: item.key };
          const nextItem = {
            ...prevOriginal, value: nextValue, raw: nextValue, local_raw: nextValue, is_default: false,
            display: humanDisplayValue(prevOriginal, nextValue, fileNames),
          };
          setOriginal(nextItem);
          if (matrixCellPaint.has(item.key)) matrixCellPaint.get(item.key)(nextValue);
          else if (el._nodes.control && el._nodes.control.paint) el._nodes.control.paint(nextValue);
          setFieldState(el, "default");
        }
        haptic("success");
        if (resp.notice) showToast(resp.notice, "warn");
        else showToast(
          wasDangerous ? texts.miniapp_settings_dangerous_saved_toast_text : texts.miniapp_settings_saved_toast_text,
          "success",
        );
        return;
      }
      // Неизвестный/непредвиденный исход batch — единственный оставшийся повод перечитать
      // реестр целиком; `allInFlight` (модульная переменная выше) не даёт этому совпасть по
      // времени со вторым таким же вызовом (onCityPick, другой saveToggle) и отправить второй
      // GET, пока первый ещё летит.
      await loadAndRender();
    } catch (err) {
      if (!isAuthError(err)) {
        if (el._nodes.control && el._nodes.control.paint) el._nodes.control.paint(item.value);
        setFieldState(el, "error", { text: errorText(err, texts.miniapp_settings_error_toast_text || "") });
      }
    } finally {
      busyToggle = false;
    }
  }

  // ── матрица «трек × вопрос» (D-17 Task 3, владелец 03.09: «одна строка на вопрос, три
  // маленьких тумблера вместо трёх отдельных строк на каждый»). Заменяет флат-список ТОЛЬКО
  // визуально — group.items (тот же список reg_q_*) остаётся в ответе для поиска (T-19-45,
  // sectionItemsFlat выше) и для diff/stale базовых значений ("полная" колонка — реальный
  // ключ реестра, её original уже пришёл в group.items). Party/short — трек-композиты без
  // отдельного item_spec (сервер их не рисует строкой), original им собирает сам экран.
  function matrixColumnLabel(track) {
    if (track === "party") return texts.miniapp_settings_reg_matrix_party_label_text || "";
    if (track === "short") return texts.miniapp_settings_reg_matrix_short_label_text || "";
    return texts.miniapp_settings_reg_matrix_full_label_text || "";
  }

  // Task 260915-skg (P2, T-skg matrix): «party»/«short» ячейки матрицы приходят с сервера уже
  // строкой "on"/"off" (миниapp/routers/settings.py::_reg_questions_matrix), а «Полная» колонка
  // берёт originalItems из ОБЫЧНОГО item.value — булев из get_setting_typed (_item_for). Обе
  // формы нормализуются здесь, а не хардкодом `=== "on"` — иначе колонка «Полная» ВСЕГДА пуста.
  function isOn(value) {
    return value === "on" || value === true;
  }

  function matrixCellDisplay(value) {
    return isOn(value) ? (texts.miniapp_settings_value_set_text || "") : (texts.miniapp_settings_value_not_set_text || "");
  }

  function reconcileRegistrationDrafts(sections) {
    const editable = new Map();
    for (const section of sections) {
      for (const group of section.groups) {
        if (!group.matrix && group.token !== "reg_prompts") continue;
        for (const item of group.items) editable.set(item.key, item.editable !== false);
        for (const row of group.matrix?.rows || []) {
          const rowEditable = editable.get(row.full.key) !== false;
          for (const cell of [row.full, row.party, row.short]) {
            editable.set(cell.key, rowEditable && cell.editable !== false);
          }
        }
      }
    }
    // Устаревший черновик может остаться в сессии даже после смены города или права записи.
    for (const key of pending.keys()) {
      if (!editable.has(key) && !registrationEditable.has(key)) continue;
      if (editable.get(key)) continue;
      pending.delete(key);
      fileNames.delete(key);
      clearDelegateShown(key);
    }
    registrationEditable = editable;
  }

  function buildMatrixToggle(row, track, cell, hint) {
    const key = cell.key;
    const editable = registrationEditable.get(key) === true;
    if (editable && track !== "full" && !pending.has(key)) {
      // party/short — синтетический original (нет отдельного item_spec с сервера): raw
      // отсутствует у унаследованного/неустановленного значения (тот же смысл, что raw=null
      // у обычной настройки «по умолчанию», stale-сверка submitDiff читает его наравне).
      originalItems.set(key, {
        key, base_key: key, type: "toggle",
        label: `${row.label} — ${matrixColumnLabel(track)}`,
        value: cell.value, raw: cell.is_inherited ? null : (cell.local_raw ?? cell.value),
        display: matrixCellDisplay(cell.value), is_default: cell.is_inherited,
        dangerous: false, confirm_text: null,
      });
    }
    const btn = h("button", {
      type: "button", class: `settings-matrix-toggle settings-matrix-toggle-${track}`,
      "aria-label": `${row.label} — ${matrixColumnLabel(track)}`,
      "aria-pressed": "false",
      disabled: !editable,
      title: !editable ? hint : null,
      onClick: editable ? () => {
        if (busyBatch) return;
        const next = isOn(matrixCellValue(key)) ? "off" : "on";
        setPending(key, next);
      } : null,
    }, icon("check"));
    function paint(value) {
      const on = isOn(value);
      btn.classList.toggle("on", on);
      btn.setAttribute("aria-pressed", on ? "true" : "false");
      const original = originalItems.get(key);
      const inherited = editable
        ? track !== "full" && original?.is_default && !pending.has(key)
        : cell.is_inherited;
      btn.classList.toggle("is-inherited", Boolean(inherited));
    }
    if (editable) matrixCellPaint.set(key, paint);
    paint(editable ? matrixCellValue(key) : cell.value);
    return btn;
  }

  function buildMatrixRow(row, hint) {
    return h("div", { class: "settings-matrix-row" },
      h("span", { class: "settings-matrix-row-label", text: row.label }),
      h("div", { class: "settings-matrix-row-toggles" },
        buildMatrixToggle(row, "full", row.full, hint),
        buildMatrixToggle(row, "party", row.party, hint),
        buildMatrixToggle(row, "short", row.short, hint),
      ),
    );
  }

  function buildMatrix(group) {
    // При возврате с другого экрана черновик сверяется с тем значением,
    // с которого начали правку, даже если другой менеджер уже успел сохранить.
    matrixCellPaint.clear();
    for (const item of group.items) {
      if (!pending.has(item.key)) setOriginal(item);
    }
    const hint = group.matrix.readonly_hint;
    return h("div", { class: "settings-matrix" },
      hint ? h("p", { class: "label-role", text: hint }) : null,
      h("div", { class: "settings-matrix-head" },
        h("span", { class: "settings-matrix-head-question" }),
        h("span", { class: "settings-matrix-head-col", text: matrixColumnLabel("full") }),
        h("span", { class: "settings-matrix-head-col", text: matrixColumnLabel("party") }),
        h("span", { class: "settings-matrix-head-col", text: matrixColumnLabel("short") }),
      ),
      ...group.matrix.rows.map((row) => buildMatrixRow(row, hint)),
    );
  }

  function appendFeatureStatus(rowsWrap, group) {
    for (const line of group.status_lines || []) {
      rowsWrap.append(h("p", { class: "label-role", text: line }));
    }
  }

  function mountGroupItem(parent, item) {
    const row = buildRow(item);
    itemIndex.set(item.key, row);
    setOriginal(item);
    parent.append(row.el);
  }

  // Те же три кучи, что у чат-админки. Подписи и строки шапки приходят в группе,
  // экран их не выдумывает. Поиск по-прежнему идёт по group.items.
  function appendFeatureBody(rowsWrap, group) {
    appendFeatureStatus(rowsWrap, group);
    const byBase = new Map();
    for (const item of group.items || []) {
      if (item.base_key && !byBase.has(item.base_key)) byBase.set(item.base_key, item);
    }
    for (const pile of group.piles || []) {
      rowsWrap.append(h("p", { class: "settings-group-title", text: pile.label }));
      const keys = pile.keys || [];
      if (!keys.length && group.empty_text) {
        rowsWrap.append(h("p", { class: "label-role", text: group.empty_text }));
      }
      for (const key of keys) {
        const item = byBase.get(key);
        if (item) mountGroupItem(rowsWrap, item);
      }
    }
    const rareKeys = (group.rare && group.rare.keys) || [];
    if (!rareKeys.length) return;
    const rareBody = h("div", { class: "settings-rare-body hidden" });
    for (const key of rareKeys) {
      const item = byBase.get(key);
      if (item) mountGroupItem(rareBody, item);
    }
    rowsWrap.append(h("button", {
      class: "btn ghost", type: "button", text: group.rare.label || "",
      onClick: () => {
        rareBody.classList.toggle("hidden");
        if (!rareBody.classList.contains("hidden") && typeof requestAnimationFrame === "function") {
          requestAnimationFrame(() => fitTextareas(rareBody));
        }
      },
    }), rareBody);
  }

  // ── карточка группы: заголовок-кнопка (счётчик + шеврон, вращение — CSS .collapsed) +
  // тело со строками (или матрицей — reg_questions, см. выше). ────────────────────────────
  function buildGroupCard(group, isFirst, sectionTotal) {
    const rowsWrap = h("div", { class: "settings-group-body" });
    if (group.theme_preview) {
      rowsWrap.append(buildThemePreviewBlock(group));
      scheduleThemePreviewRefresh(); // «один раз после первой отрисовки» (докстринг выше)
    }
    if (group.matrix) {
      appendFeatureStatus(rowsWrap, group);
      rowsWrap.append(buildMatrix(group));
    } else if (group.piles) {
      appendFeatureBody(rowsWrap, group);
    } else {
      for (const item of group.items) {
        mountGroupItem(rowsWrap, item);
      }
    }
    // Квик 12.09 (UI-аудит, пункт 4): «N из M» — M считает не только эту карточку, а весь
    // раздел (тумблеры раздела подняты над карточками групп, см. renderSectionBody), иначе
    // карточка «Оплата» показывала «12» вместо «12 из 14» и выглядела так, будто в ней ВСЕ
    // настройки раздела.
    const countText = (texts.miniapp_settings_group_count_text || "")
      .replace("{shown}", String(group.items.length)).replace("{total}", String(sectionTotal));
    const countEl = h("span", { class: "settings-group-count", text: countText });
    const chevron = h("span", { class: "settings-group-chevron" }, icon("chevron-down"));
    const wrap = h("div", { class: "settings-group" });
    wrap.dataset.token = group.token;
    // Квик 12.09 (UI-аудит, пункт 14): группа с той же подписью, что раздел (например
    // «💳 Оплата» внутри раздела «Оплата»), не повторяет заголовок под шапкой раздела —
    // сравниваем СЫРЫЕ подписи (до labelText), aria-label шапки остаётся group.label, так что
    // для скринридера заголовок не пропадает.
    const sameAsSection = Boolean(section && group.label === section.label);
    const head = h("button", {
      class: "settings-group-head", type: "button", "aria-label": group.label, "aria-expanded": "true",
      onClick: () => onGroupHeadClick(group.token, wrap),
    },
      sameAsSection ? null : h("span", { class: "settings-group-title", text: group.label }),
      countEl, chevron,
    );
    wrap.append(head, rowsWrap);

    const stored = loadCollapsed(group.token);
    const collapsed = stored != null ? stored : !isFirst;
    groupCollapsedState.set(group.token, collapsed);
    wrap.classList.toggle("collapsed", collapsed);
    head.setAttribute("aria-expanded", collapsed ? "false" : "true");
    return wrap;
  }

  function onGroupHeadClick(token, wrap) {
    const next = !groupCollapsedState.get(token);
    groupCollapsedState.set(token, next);
    saveCollapsed(token, next);
    wrap.classList.toggle("collapsed", next);
    const head = wrap.querySelector(".settings-group-head");
    if (head) head.setAttribute("aria-expanded", next ? "false" : "true");
    if (!next && typeof requestAnimationFrame === "function") {
      requestAnimationFrame(() => fitTextareas(wrap));
    }
  }

  // ── блок «Анкета мероприятия» (30-07 задача 2) — сегмент «Старая/Новая анкета» + восемь
  // строк-тумблеров с человеческими подписями/пояснениями (formV2Text, задача 1). Сохранение
  // — ТОТ ЖЕ `POST /admin/settings/batch`, что и обычный тумблер `saveToggle` выше (единый
  // механизм записи), но без `repaintRow`/`itemIndex` (эти 9 строк не входят в обычный
  // флат-список тумблеров раздела — renderSectionBody их оттуда исключает, см. ниже), поэтому
  // перекраска — точечная, самим блоком. Сегмент переключается без confirm-box (реш. 6,
  // 30-CONTEXT.md: обратимо, данные не теряются) — в отличие от `openDangerToggleConfirm`.
  async function saveManagerToggle(item, nextValue) {
    if (busyToggle) return null;
    busyToggle = true;
    try {
      const resp = await api("/admin/settings/batch", { method: "POST", body: batchRequest(payload.assignment_version,
        [{ key: item.key, value: nextValue }],
        { [item.key]: batchBase(item) },
        [],
      ) });
      if (resp.errors && resp.errors[item.key]) {
        showToast(errorText({ status: 400 }, texts.miniapp_settings_error_toast_text || ""), "warn");
        return null;
      }
      if (resp.saved && resp.saved.includes(item.key) && resp.items && resp.items[0]) {
        haptic("success");
        if (resp.notice) showToast(resp.notice, "warn");
        else showToast(texts.miniapp_settings_saved_toast_text, "success");
        return resp.items[0];
      }
      return null;
    } catch (err) {
      if (!isAuthError(err)) showToast(errorText(err, texts.miniapp_settings_error_toast_text || ""), "warn");
      return null;
    } finally {
      busyToggle = false;
    }
  }

  function buildFormManagerBlock(regFormItems) {
    const master = regFormItems.get(FORM_MANAGER_MASTER_KEY);
    if (!master || FORM_MANAGER_ROWS.some((r) => !regFormItems.get(r.key))) return null;

    const card = h("div", { class: "card" });
    card.append(
      h("h1", { text: formV2Text("mgr_title") }),
    );
    function cityRow(item) {
      const row = buildRow(item);
      itemIndex.set(item.key, row);
      setOriginal(item);
      return row.el;
    }

    // Сегмент во всю ширину — крупнее обычных `.hub-seg` (48px/36px, `.brand`, ПРАВКА к
    // макету 50→48/38→36, 30-UI-SPEC.md). Подписи вариантов — `option_labels` реестра
    // (`reg_form_v2_enabled`, план 30-01), а не новый ключ — та же надпись уже человеческая.
    const seg = h("div", { class: "hub-seg brand", role: "radiogroup", "aria-label": formV2Text("mgr_master_label") });
    function paintSeg() {
      seg.replaceChildren();
      for (const value of ["off", "on"]) {
        const optLabel = (master.option_labels && master.option_labels[value]) || value;
        seg.append(h("button", {
          class: `hub-seg-btn${master.value === value ? " active" : ""}`,
          type: "button", role: "radio", "aria-checked": master.value === value ? "true" : "false",
          text: optLabel,
          onClick: async () => {
            if (master.value === value) return;
            const fresh = await saveManagerToggle(master, value);
            if (fresh) {
              master.raw = fresh.raw;
              master.local_raw = fresh.local_raw;
              master.value = fresh.value;
              master.option_labels = fresh.option_labels || master.option_labels;
            }
            paintSeg();
          },
        }));
      }
    }
    if (master.key !== master.base_key || master.editable === false) {
      card.append(cityRow(master));
    } else {
      paintSeg();
      card.append(seg);
    }
    card.append(h("p", { class: "label-role", text: formV2Text("mgr_included_eyebrow") }));

    const rowsWrap = h("div", { class: "settings-toggle-list" });
    for (const row of FORM_MANAGER_ROWS) {
      const item = regFormItems.get(row.key);
      if (item.key !== item.base_key || item.editable === false) {
        rowsWrap.append(cityRow(item));
        continue;
      }
      const title = h("div", { class: "st", text: formV2Text(`mgr_${row.text}_label`) });
      const hint = h("div", { class: "ss", text: formV2Text(`mgr_${row.text}_hint`) });
      const pill = h("span", { class: `sw${item.value === "on" ? " on" : ""}` }, h("i", {}));
      const line = h("div", {
        class: "swrow", role: "switch",
        "aria-checked": item.value === "on" ? "true" : "false",
        "aria-label": formV2Text(`mgr_${row.text}_label`),
        onClick: async () => {
          const next = item.value === "on" ? "off" : "on";
          const fresh = await saveManagerToggle(item, next);
          if (fresh) { item.raw = fresh.raw; item.local_raw = fresh.local_raw; item.value = fresh.value; }
          line.setAttribute("aria-checked", item.value === "on" ? "true" : "false");
          pill.classList.toggle("on", item.value === "on");
        },
      }, h("div", {}, title, hint), pill);
      rowsWrap.append(line);
    }
    card.append(rowsWrap);
    card.append(h("button", {
      class: "btn ghost", type: "button",
      onClick: () => { location.hash = "#/form"; },
    }, icon("eye"), h("span", { text: formV2Text("mgr_preview_button") })));
    return card;
  }

  // ── тело раздела: тумблеры раздела (флат-список строк) + карточки групп. ─────────────────
  function renderSectionBody() {
    themeRequest.invalidate();
    clearTimeout(themePreviewTimer);
    themePreviewGroupItems = null;
    themePreviewPlate = null;
    themePreviewHeader = null;
    themePreviewVars = null;
    sectionsWrap.replaceChildren();
    // Девять ключей «Анкета 2.0» — свой блок выше списка. Раздел form отдаёт их
    // своими тумблерами. Строка хаба row-questions этих ключей не забирает (там тексты),
    // поэтому блок читает их из всего ответа settings/all и не рисует второй раз.
    let managerToggles = section.toggles;
    if (code === "form" || code === "row-questions") {
      const regFormItems = collectFormManagerItems(payload);
      const block = buildFormManagerBlock(regFormItems);
      if (block) {
        sectionsWrap.append(block);
        if (code === "form") {
          managerToggles = section.toggles.filter((item) => !FORM_MANAGER_KEYS.has(item.base_key));
        }
      }
    }
    if (managerToggles.length) {
      const toggleList = h("div", { class: "settings-toggle-list" });
      for (const item of managerToggles) {
        const row = buildRow(item);
        itemIndex.set(item.key, row);
        setOriginal(item);
        toggleList.append(row.el);
      }
      sectionsWrap.append(toggleList);
    }
    // Квик 12.09 (UI-аудит, пункт 4): M считается один раз на раздел — тумблеры раздела +
    // items всех групп раздела (тумблеры не входят ни в одну карточку группы). 30-07: девять
    // ключей «Анкета 2.0» продолжают считаться в M раздела (`section.toggles.length` —
    // сырой список сервера, не отфильтрованный `managerToggles`) — они по-прежнему настройки
    // раздела «form», просто показаны в своём блоке, а не флат-строкой.
    const sectionTotal = section.toggles.length
      + section.groups.reduce((sum, g) => sum + (g.items ? g.items.length : 0), 0);
    section.groups.forEach((group, idx) => {
      sectionsWrap.append(buildGroupCard(group, idx === 0 && !managerToggles.length, sectionTotal));
    });
    mountCloseSeason(payload && payload.close_season);
    if (code === "row-chat") mountChatAccess();
  }

  function safeHttp(raw) {
    if (!raw) return "";
    let url = null;
    try { url = new URL(String(raw)); } catch (_) { url = null; }
    if (!url || (url.protocol !== "https:" && url.protocol !== "http:")) return "";
    return url.href;
  }

  function openExternal(url) {
    const href = safeHttp(url);
    if (!href) return;
    if (tg && typeof tg.openTelegramLink === "function" && href.includes("t.me/")) {
      tg.openTelegramLink(href);
      return;
    }
    if (tg && typeof tg.openLink === "function") {
      tg.openLink(href);
      return;
    }
    window.open(href, "_blank", "noopener");
  }

  function mountChatAccess() {
    const box = h("div", { class: "card" });
    sectionsWrap.append(box);
    api("/chat/home", { quiet: true }).then((page) => {
      if (!page || !root.contains(box)) return;
      const actions = Array.isArray(page.actions) ? page.actions : [];
      const chats = Array.isArray(page.chats) ? page.chats : [];
      const overview = safeHttp(page.overview_url);
      if (!actions.length && !chats.length && !overview) return;
      if (page.title) box.append(h("h2", { text: page.title }));
      for (const action of actions) {
        if (!action || !action.label) continue;
        box.append(h("button", {
          type: "button",
          class: "btn secondary",
          text: action.label,
          onClick: () => openExternal(action.url),
        }));
      }
      for (const chat of chats) {
        if (chat && chat.summary) box.append(h("p", { text: chat.summary }));
      }
      if (overview && page.overview_label) {
        box.append(h("button", {
          type: "button",
          class: "btn ghost",
          text: page.overview_label,
          onClick: () => openExternal(overview),
        }));
      }
    }).catch(() => {});
  }

  function mountCloseSeason(copy) {
    if (code !== "row-rare" || !copy) return;
    const box = h("div", { class: "confirm-box hidden" },
      h("p", { text: copy.dialog || "" }),
      h("button", {
        class: "btn", type: "button", text: copy.confirm || "",
        onClick: () => { closeSeason(); },
      }),
      h("button", {
        class: "btn ghost", type: "button", text: copy.cancel || "",
        onClick: () => { box.close(); },
      }),
    );
    box.open = () => box.classList.remove("hidden");
    box.close = () => box.classList.add("hidden");
    const title = h("div", { class: "flat-row-title muted", text: copy.label || "" });
    const meta = h("div", { class: "flat-row-meta", text: copy.meta || "" });
    const row = h("button", {
      type: "button", class: "flat-row",
      onClick: () => box.open(),
    }, h("div", { class: "flat-row-body" }, title, meta));
    sectionsWrap.append(h("div", { class: "flat-list" }, row), box);
  }

  function closeSeasonNotice(source) {
    if (!source) return "";
    if (source.text) return source.text;
    const errors = source.errors;
    if (!errors || typeof errors !== "object") return "";
    const values = Object.values(errors);
    return values.length ? (values[0] || "") : "";
  }

  async function closeSeason() {
    let resp;
    try {
      resp = await api("/admin/settings/close-season", {
        method: "POST",
        quiet: true,
        body: {
          changes: [{ key: "setup_wizard_dismissed", value: "off" }],
          base: {},
          confirm: [],
        },
      });
    } catch (err) {
      showToast(closeSeasonNotice(err && err.payload), "warn");
      return;
    }
    if (resp && resp.ok === true) {
      navigate("#/hub");
      return;
    }
    showToast(closeSeasonNotice(resp), "warn");
  }

  // Квик 260915-skg (P5): развернуть группу-владельца ключа и подсветить строку тем же
  // приёмом, что saveToggle уже делает после сохранения (класс `is-flash`, 400мс). Ключ без
  // своей строки в itemIndex (трек-композиты матрицы `reg_q_*__party/__short`, а также «полная»
  // строка вопроса матрицы — у неё тоже нет отдельного DOM-узла, три ячейки сидят в одной
  // строке) — скроллим к карточке группы с матрицей целиком, тумблер НЕ переключаем: клик по
  // результату поиска — «покажи настройку», решение остаётся за менеджером.
  function expandGroupWrap(wrap) {
    if (!wrap) return;
    const token = wrap.dataset.token;
    groupCollapsedState.set(token, false);
    saveCollapsed(token, false);
    wrap.classList.remove("collapsed");
    const head = wrap.querySelector(".settings-group-head");
    if (head) head.setAttribute("aria-expanded", "true");
  }

  function flashEl(el) {
    if (!el) return;
    el.classList.add("is-flash");
    setTimeout(() => el.classList.remove("is-flash"), 400);
  }

  function revealTargetKey(key) {
    if (!key) return;
    const row = itemIndex.get(key);
    if (row && row.el) {
      const wrap = row.el.closest ? row.el.closest(".settings-group") : null;
      expandGroupWrap(wrap);
      const rare = row.el.closest?.(".settings-rare-body");
      if (rare) {
        rare.classList.remove("hidden");
        fitTextareas(rare);
      }
      if (row.el.scrollIntoView) row.el.scrollIntoView({ block: "center" });
      flashEl(row.el);
      return;
    }
    for (const group of section.groups) {
      if (!group.matrix) continue;
      const inMatrix = group.matrix.rows.some(
        (row2) => row2.full.key === key || row2.party.key === key || row2.short.key === key,
      );
      if (!inMatrix) continue;
      const wrap = sectionsWrap.querySelector(`[data-token="${group.token}"]`);
      expandGroupWrap(wrap);
      if (wrap && wrap.scrollIntoView) wrap.scrollIntoView({ block: "center" });
      flashEl(wrap);
      return;
    }
  }

  // Поиск по подписи внутри уже отфильтрованного раздела. Клик открывает саму настройку.
  function buildSearchRow(item, ranges, sectionToken) {
    const titleEl = h("div", { class: "flat-row-title" });
    titleEl.replaceChildren(...highlightMatch(h, item.label, ranges.label));
    const metaEl = item.help ? h("div", { class: "flat-row-meta" }) : null;
    if (metaEl) metaEl.replaceChildren(...highlightMatch(h, item.help, ranges.help));
    return h("button", {
      type: "button", class: "flat-row", "aria-label": item.label,
      onClick: () => {
        const target = `#/settings/${sectionToken}/${item.key}`;
        // При повторном выборе того же результата браузер не отправляет hashchange.
        if (targetKey === item.key) {
          searchInput.value = "";
          onSearchInput();
          revealTargetKey(item.key);
          return;
        }
        navigate(target);
      },
    },
      h("div", { class: "flat-row-body" }, titleEl, metaEl),
      h("span", { class: "flat-row-chev" }, icon("chevron-right")),
    );
  }

  function renderSearchEmpty(show, query, items) {
    searchEmpty.classList.toggle("hidden", !show);
    if (!show) return;
    const suggestions = suggestTerms(items || [], query, 3);
    const template = texts.miniapp_settings_search_suggest_text || "";
    const parts = template.split("{suggestions}");
    const suggestRow = suggestions.length
      ? h("p", { class: "settings-search-suggest" },
          parts[0] || "",
          ...suggestions.map((w) => h("button", {
            class: "chip", type: "button", text: w,
            onClick: () => { searchInput.value = w; onSearchInput(); },
          })),
          parts[1] || "",
        )
      : null;
    const scope = new Set(section.groups
      .filter((group) => group.items.some((item) => item.editable !== false))
      .map((group) => labelText(group.label)).filter(Boolean));
    const settingsLabel = labelText(sectionLabelsFromDom().settings || "");
    const otherEditors = (payload.sections || []).flatMap(({ token, label }) => {
      if (token === code) return [];
      const editor = resolveSection(payload, token);
      if (!editor || !sectionItemsFlat(editor, payload.city_header).length) return [];
      return h("button", {
        class: "btn ghost", type: "button", text: labelText(label),
        onClick: () => navigate(`#/settings/${token}`),
      });
    });
    searchEmpty.replaceChildren(
      ...[
        h("h2", { text: texts.miniapp_settings_search_empty_heading_text || "" }),
        h("p", { text: [...scope].join(" · ") || title.textContent }),
        h("p", { text: texts.miniapp_settings_search_empty_body_text || "" }),
        suggestRow,
        settingsLabel && otherEditors.length > 0 && h("details", {},
          h("summary", { text: settingsLabel }),
          h("div", { class: "chips" }, ...otherEditors),
        ),
        settingsLabel && otherEditors.length === 0 && h("button", {
          class: "btn ghost", type: "button", text: settingsLabel,
          onClick: () => navigate("#/settings"),
        }),
      ].filter(Boolean),
    );
  }

  function onSearchInput() {
    const query = searchInput.value.trim();
    searchClear.classList.toggle("hidden", !searchInput.value);
    if (!query || !section) {
      resultsWrap.classList.add("hidden");
      sectionsWrap.classList.remove("hidden");
      searchCount.textContent = "";
      searchCount.classList.remove("active");
      renderSearchEmpty(false, query);
      return;
    }
    const items = sectionItemsFlat(section, payload.city_header);
    const results = searchFilter(items, query);
    const sectionToken = code;
    const rows = results.map(({ item, ranges }) => buildSearchRow(item, ranges, sectionToken));
    sectionsWrap.classList.add("hidden");
    resultsWrap.classList.toggle("hidden", rows.length === 0);
    resultsWrap.replaceChildren(h("div", { class: "flat-list" }, ...rows));
    searchCount.textContent = (texts.miniapp_settings_search_count_text || "")
      .replace("{shown}", String(rows.length)).replace("{total}", String(items.length));
    searchCount.classList.add("active");
    renderSearchEmpty(rows.length === 0, query, items);
  }

  // ── загрузка/перезагрузка ────────────────────────────────────────────────────────────
  async function loadAndRender() {
    clearPreviewTimers();
    itemIndex.clear();
    groupCollapsedState.clear();
    clearState();
    resultsWrap.classList.add("hidden");
    resultsWrap.replaceChildren();
    sectionsWrap.classList.remove("hidden");
    searchInput.disabled = true;
    searchCount.textContent = "";
    searchCount.classList.remove("active");
    searchEmpty.classList.add("hidden");
    renderSkeleton(Object.keys(texts).length > 0);
    let data;
    try {
      if (!allInFlight) allInFlight = api("/admin/settings/all").finally(() => { allInFlight = null; });
      data = await allInFlight;
    } catch (err) {
      clearState();
      if (isAuthError(err)) return;
      stateWrap.append(errorState(h, {
        me, text: errorText(err, texts.miniapp_settings_load_error_text || ""), retry: loadAndRender,
      }));
      return;
    }
    if (!root.contains(title)) return; // Перешли в другой раздел, пока загружался этот город.
    payload = data;
    reconcileRegistrationDrafts(data.sections || []);
    applyServerTexts({ screen_texts: data.screen_texts, form_v2_texts: data.form_v2_texts });
    texts = data.texts || {};
    section = resolveSection(data, code);
    clearState();

    const heading = section && section.label ? section.label : labelText(sectionLabelsFromDom().settings || "");
    title.textContent = labelText(heading);

    if (!section) {
      sectionsWrap.replaceChildren(emptyState(h, { me, text: texts.miniapp_settings_load_error_text || "" }));
      cityBar.classList.add("hidden");
      searchInput.disabled = true;
      return;
    }

    searchInput.disabled = false;
    searchInput.placeholder = texts.miniapp_settings_search_placeholder_text || "";
    buildCityBar(data.city_header);
    renderSectionBody();
    updateBatchBar();
    for (const key of pending.keys()) scheduleDelegateFieldPreview(key);
    if (targetKey) revealTargetKey(targetKey);
    if (searchInput.value) onSearchInput();
  }

  await loadAndRender();
}

export function unmount() {
  stopDelegatePreview();
  stopThemePreview();
  if (activeScrollHandler) {
    window.removeEventListener("scroll", activeScrollHandler);
    activeScrollHandler = null;
  }
  if (activeDiffCleanup) {
    activeDiffCleanup();
    activeDiffCleanup = null;
  }
}
