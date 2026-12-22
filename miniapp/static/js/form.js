// Общие формо-компоненты (план 21-04, D-22): один рендерер поля анкеты по типу + матрица
// состояний + dirty/diff + confirm-box + headless-утилиты (поиск, свёртка группы), которые
// фаза 22 переиспользует для веб-настроек без второго набора компонентов.
//
// Правило 0-хардкода (D-25): ни одного текстового литерала, обращённого к человеку. Подписи —
// только из `spec` (reg_engine.step_spec, приходит с сервера) или из параметров, которые
// вызывающий экран передаёт из реестра/ответа API (`payload.text`, `labels.*`,
// `confirmText`/`cancelText`/`text` в confirmBox). Здесь этому правилу подчиняется КАЖДАЯ
// строка — даже подпись кнопки confirmBox приходит параметром, как в screens/settings.js.
//
// `isAuthError` перенесён сюда из screens/task_edit.js и screens/settings.js (был дословным
// дублем) — сигнатура расширена вторым необязательным параметром `excludeReasons`, чтобы оба
// экрана сохранили СВОЁ прежнее поведение (какие причины 403 не считаются гейтом авторизации)
// без копии тела функции. `errorText` квиком 12.09 (UI-аудит, пункт 8) переехал в ui.js
// (общий примитив тоста живёт рядом) — здесь оставлен реэкспорт, чтобы существующие импорты
// (screens/applications.js, screens/task_edit.js) не переписывались.

import { icon } from "./icons.js";
import { flatRow, errorText, labelText } from "./ui.js";
import { buildV2Control } from "./form_types.js";

export { errorText };

// Фаза 22 (D-05, Reuse Contract 21-UI-SPEC): тот же рендерер обслуживает реестр настроек —
// ветки toggle/photo/list, адаптер settingSpec(), нестрогий поиск (D-15). Модуль остаётся
// импортируемым в чистом node (поведенческий тест поиска): на уровне модуля нет обращений
// к document/window — DOM только внутри функций, вызываемых экраном.

// ── isAuthError (перенос из task_edit.js/settings.js) ────────────────────────────────────

// UAT 07.09 (T-d6t-04): маркер «все включённые шаги отвечены» в `reg_drafts.step` —
// зеркало `reg_engine.STEP_DONE`, расхождение ловит сторож в тестах (regex по строке ниже).
export const STEP_DONE = "__done__";

// Перенесено из screens/form.js без изменения прежних веток (неизвестный ключ/null -> 0,
// известный ключ -> его индекс) + одна новая: маркер STEP_DONE -> specs.length — мастер
// сам уходит на экран отправки, drawStep() уже так устроен (stepIndex >= specs.length).
export function stepIndexFromKey(specs, stepKey) {
  if (!stepKey) return 0;
  if (stepKey === STEP_DONE) return specs.length;
  const idx = specs.findIndex((s) => s.key === stepKey);
  if (idx >= 0) return idx;
  const owner = specs.findIndex((s) => {
    const parts = s && s.composite && s.composite.parts;
    return Array.isArray(parts) && parts.some((part) => part && part.key === stepKey);
  });
  return owner >= 0 ? owner : 0;
}

// UAT 07.09 (находка 1): 400 с полями ошибок ({reason: "invalid", errors: {column: text}})
// раньше попадал в общую ветку errorText, у которой для этого кода нет текста — плашка
// рисовалась пустой, делегат жал «Отправить изменения» и не понимал, почему ничего не
// происходит. Возвращает карту ошибок только для этого конкретного кода, иначе null.
export function validationErrors(err) {
  if (!err || err.status !== 400 || err.reason !== "invalid") return null;
  const errors = err.payload && err.payload.errors;
  if (!errors || typeof errors !== "object" || !Object.keys(errors).length) return null;
  return errors;
}

// Первая запись карты ошибок (порядок ключей объекта) — {column, text} либо null.
export function firstFieldError(errors) {
  if (!errors) return null;
  const column = Object.keys(errors)[0];
  if (column === undefined) return null;
  return { column, text: errors[column] };
}

export function isAuthError(err, excludeReasons) {
  if (!err) return false;
  if (err.status === 401 || err.status === 503) return true;
  if (err.status === 403) {
    const except = excludeReasons || [];
    return !except.includes(err.reason);
  }
  return false;
}

// ── field(): рендер поля анкеты по spec.type ──────────────────────────────────────────

function textControl(h, spec, value, onChange, type, inputmode) {
  const attrs = { class: "input", type, id: `f-${spec.key}` };
  if (inputmode) attrs.inputmode = inputmode;
  if (spec.max_len) attrs.maxlength = String(spec.max_len);
  const input = h("input", attrs);
  input.value = value || "";
  let extra = null;
  if (spec.max_len) {
    extra = h("div", { class: "field-counter hidden" });
    const paint = () => {
      const len = input.value.length;
      extra.textContent = `${len}/${spec.max_len}`;
      extra.classList.toggle("hidden", len < spec.max_len * 0.9);
    };
    input.addEventListener("input", () => { onChange(input.value); paint(); });
    paint();
  } else {
    input.addEventListener("input", () => onChange(input.value));
  }
  return { control: input, extra };
}

function textareaControl(h, spec, value, onChange) {
  const attrs = {
    class: spec.fit ? "input input--fit" : "input",
    id: `f-${spec.key}`,
    rows: spec.fit ? "1" : "4",
  };
  if (spec.single_line) attrs["data-single-line"] = "1";
  if (spec.max_len) attrs.maxlength = String(spec.max_len);
  const area = h("textarea", attrs);
  area.value = value || "";
  // border-box: в высоту входят рамки, scrollHeight — нет. Иначе последняя строка
  // остаётся за краем и поле прокручивается внутри себя.
  const grow = () => {
    area.style.height = "auto";
    const border = (typeof area.offsetHeight === "number" && typeof area.clientHeight === "number")
      ? area.offsetHeight - area.clientHeight
      : 0;
    area.style.height = `${area.scrollHeight + border}px`;
  };
  const fitNow = () => {
    if (typeof area.clientWidth === "number" && area.clientWidth <= 0) return;
    grow();
  };
  area._fitText = fitNow;
  if (spec.fit && typeof ResizeObserver === "function") {
    let lastWidth = -1;
    const ro = new ResizeObserver((entries) => {
      const width = entries[0] && entries[0].contentRect ? entries[0].contentRect.width : 0;
      if (!(width > 0) || width === lastWidth) return;
      lastWidth = width;
      grow();
    });
    ro.observe(area);
  }
  if (spec.fit && typeof requestAnimationFrame === "function") {
    requestAnimationFrame(fitNow);
  }
  // Владелец 17.09 (развилка резюме, ветка «Написать текстом»): та же плашка-счётчик, что у
  // однострочных полей с лимитом (textControl выше) — клиентская подмена типа шага в
  // `screens/form.js::drawStep` кладёт `spec.max_len` (уже 4000, reg_engine._LONG_TEXT_STEPS)
  // на этот же textarea, второго лимита не заводим.
  let extra = null;
  if (spec.max_len) {
    extra = h("div", { class: "field-counter hidden" });
    const paintCounter = () => {
      const len = area.value.length;
      extra.textContent = `${len}/${spec.max_len}`;
      extra.classList.toggle("hidden", len < spec.max_len * 0.9);
    };
    area.addEventListener("input", paintCounter);
    paintCounter();
  }
  // Приёмка 17.09 (паттерн «Дальше неактивна без ответа», п.3): гейт — ТОЛЬКО у клиентской
  // подмены «resume» на ветке «Написать текстом» (`spec.__resumeForkText`, `screens/form.js::
  // drawStep`) — обычные textarea-шаги (comments/expectations/резюме в режиме text_only)
  // поведение не меняют ни на байт, у них `disabled` вовсе не публикуется.
  const emit = () => {
    if (spec.single_line && /[\r\n]/.test(area.value)) {
      const flat = area.value.replace(/\r\n|\r|\n/g, "");
      if (flat !== area.value) area.value = flat;
    }
    onChange(area.value);
    grow();
  };
  if (spec.single_line) {
    area.addEventListener("keydown", (event) => {
      if (event.key === "Enter") event.preventDefault();
    });
  }
  if (!spec.__resumeForkText) {
    area.addEventListener("input", emit);
    return { control: area, extra };
  }
  let footerCb = null;
  const notifyFooter = () => { if (footerCb) footerCb(null, !area.value.trim()); };
  area.addEventListener("input", () => { emit(); notifyFooter(); });
  return {
    control: area,
    extra,
    disabled: !area.value.trim(),
    onFooterChange: (cb) => { footerCb = cb; notifyFooter(); },
  };
}

function intControl(h, spec, value, onChange) {
  const input = h("input", { class: "input", type: "number", inputmode: "numeric", id: `f-${spec.key}` });
  if (value != null) input.value = String(value);
  input.addEventListener("input", () => onChange(input.value === "" ? null : Number(input.value)));
  return { control: input };
}

// Приёмка 09.10: нативное `<input type="date">` спорило со всеми текстами шага — вопрос
// («Напиши дату рождения в формате ДД.ММ.ГГГГ»), подсказка и ошибка формата из реестра и
// движка говорят о ручном вводе «ДД.ММ.ГГГГ», а в пикер такое не впечатать. Выбрано одно:
// текстовое поле «ДД.ММ.ГГГГ», как в чате, с цифровой клавиатурой и точками, которые поле
// ставит само («15032007» → «15.03.2007»). Сервер принимает и этот формат, и ISO.
// Автоперехода нет (приёмка 17.09, находка 1): ответ уходит по «Дальше».
const DATE_DIGITS_MAX = 8;

export function maskDateInput(raw) {
  const digits = String(raw || "").replace(/\D/g, "").slice(0, DATE_DIGITS_MAX);
  const day = digits.slice(0, 2);
  const month = digits.slice(2, 4);
  const year = digits.slice(4);
  return day + (month ? `.${month}` : "") + (year ? `.${year}` : "");
}

// Ревью 10.10: правка в середине поля. Маска переписывает значение целиком, и браузер
// ставит каретку в конец — следующая цифра уезжала туда же, а лишние срезались лимитом.
// Каретка восстанавливается по числу цифр слева от неё. Backspace сразу после точки
// стирает цифру перед точкой (иначе маска тут же возвращала бы точку на место).
function digitsOf(text) {
  return String(text || "").replace(/\D/g, "");
}

export function maskDateEdit(prev, raw, caret, inputType) {
  let digits = digitsOf(raw);
  const at = caret == null ? String(raw || "").length : caret;
  let before = digitsOf(String(raw || "").slice(0, at)).length;
  const deletedOnlyDot = inputType === "deleteContentBackward"
    && digits === digitsOf(prev) && String(raw || "").length < String(prev || "").length;
  if (deletedOnlyDot && before > 0) {
    digits = digits.slice(0, before - 1) + digits.slice(before);
    before -= 1;
  }
  const value = maskDateInput(digits);
  before = Math.min(before, digitsOf(value).length);
  let pos = 0;
  for (let seen = 0; pos < value.length && seen < before; pos += 1) {
    if (/\d/.test(value[pos])) seen += 1;
  }
  return { value, caret: pos };
}

function dateControl(h, spec, value, onChange) {
  const input = h("input", { class: "input", type: "text", inputmode: "numeric", autocomplete: "off", id: `f-${spec.key}` });
  // Старое значение в ISO (нативное поле до 09.10) показываем так, как хранит сервер.
  const iso = typeof value === "string" ? value.match(/^(\d{4})-(\d{2})-(\d{2})$/) : null;
  input.value = iso ? `${iso[3]}.${iso[2]}.${iso[1]}` : (value || "");
  let prev = input.value;
  input.addEventListener("input", (e) => {
    const next = maskDateEdit(prev, input.value, input.selectionStart, e && e.inputType);
    if (next.value !== input.value) input.value = next.value;
    if (typeof input.setSelectionRange === "function") {
      try { input.setSelectionRange(next.caret, next.caret); } catch (_) { /* поле не в фокусе */ }
    }
    prev = input.value;
    onChange(input.value);
  });
  input.addEventListener("change", () => onChange(input.value));
  return { control: input };
}

// Сегмент чипов (choice-chips/yesno, порог options.length<=4, A3 21-UI-SPEC.md). «Другое»
// (spec.other_allowed) — отдельный чип-переключатель без своего текста (иконка pen-line,
// aria-label из spec.label — данные, не литерал), раскрывающий текстовое поле рядом.
//
// Приёмка 17.09 (находка 3): `spec.pick_option_text` (сервер, только когда шаг обязателен —
// см. `reg_engine.step_spec`) включает тот же контракт `footerLabel`/`disabled`/
// `onFooterChange`, что уже есть у V2-плиток `select` (`form_types.js::selectTiles`) и у
// легаси-мультивыбора выше (`multiControl`) — «Дальше» неактивна, пока ничего не выбрано.
// Поле отсутствует (админ-настройки через `settingSpec()`, будущий необязательный choice-
// шаг) — `requiresPick` остаётся `false`, разметка и поведение НЕ меняются ни на байт.
function choiceChips(h, spec, value, onChange) {
  const box = h("div", { class: "choice-chips", role: "group", "aria-label": spec.label });
  let current = value;
  const buttons = [];
  const options = spec.options || [];
  const requiresPick = Boolean(spec.pick_option_text);
  let footerCb = null;
  // Приёмка 16.09 (п. «добавь автопереход для всех вопросов, которые могут автоскипаться»):
  // тап по чипу ровно из двух вариантов (yesno и любой закрытый выбор «да/нет по факту») —
  // законченный ответ, тот же признак `{commit: true}`, что у плитки `select` (form_types.js).
  // Список из 3+ вариантов автопереход не ставит — там делегат мог промахнуться мимо нужного.
  const autoCommit = options.length === 2;

  function footerState() {
    if (!requiresPick) return { label: null, disabled: false };
    const picked = current != null && current !== "";
    return { label: picked ? null : spec.pick_option_text, disabled: !picked };
  }
  function notifyFooter() {
    if (!footerCb) return;
    const s = footerState();
    footerCb(s.label, s.disabled);
  }

  function paint() {
    for (const btn of buttons) {
      const on = btn.dataset.value === String(current);
      btn.classList.toggle("chosen", on);
      btn.setAttribute("aria-pressed", on ? "true" : "false");
    }
    notifyFooter();
  }
  for (const opt of options) {
    // UAT 07.09 (T-d6t-05): подпись — из реестра (spec.option_labels), значение остаётся
    // кодом (data-value/onChange). Анкете это не мешает — у её шагов options уже подписи,
    // option_labels у них нет, ветка `|| opt` даёт прежний рендер байт-в-байт.
    const label = (spec.option_labels && spec.option_labels[opt]) || opt;
    const btn = h("button", {
      class: "chip-choice", type: "button", text: label, "data-value": opt,
      onClick: () => { current = opt; onChange(opt, { commit: autoCommit }); paint(); },
    });
    buttons.push(btn);
    box.append(btn);
  }
  if (spec.other_allowed) {
    const otherInput = h("input", { class: "input field-other hidden", type: "text" });
    const otherBtn = h("button", {
      class: "chip-choice chip-other", type: "button", "aria-label": spec.label,
      onClick: () => {
        otherInput.classList.toggle("hidden");
        if (!otherInput.classList.contains("hidden")) otherInput.focus();
      },
    }, icon("pen-line"));
    otherInput.addEventListener("input", () => { current = otherInput.value; onChange(otherInput.value); notifyFooter(); });
    box.append(otherBtn, otherInput);
  }
  paint();
  const initial = footerState();
  return {
    control: box,
    footerLabel: initial.label,
    disabled: initial.disabled,
    onFooterChange: (cb) => { footerCb = cb; notifyFooter(); },
  };
}

// УАТ 10-11.09 (пункт 2): пустой закрытый список подсвечивал браузером первый реальный
// вариант, `change` на нём не стрелял — делегат «выбирал», не касаясь селекта, а сервер на
// пустой обязательный ввод отвечал своей ошибкой, отправить которую было нечем. Первым
// узлом — служебный placeholder-option (value=""), выбор его отдаёт наверх `null`, а не
// пустую строку (сервер обязан ответить своей ошибкой обязательности, а не записать "").
// «Другое» собрано ТЕМ ЖЕ приёмом, что choiceChips (chip-other/field-other) — общий контейнер
// заводится, только когда spec.other_allowed, иначе разметка остаётся байт-в-байт: голый
// <select> с id на нём же (связь с <label for>).
function selectControl(h, spec, value, onChange) {
  const select = h("select", { class: "input", id: `f-${spec.key}` });
  select.append(h("option", { value: "", text: spec.placeholder || "" }));
  for (const opt of spec.options || []) {
    // UAT 07.09 (T-d6t-05): та же логика, что choiceChips — value уезжает кодом, текст
    // опции — подпись из реестра, если она есть.
    const label = (spec.option_labels && spec.option_labels[opt]) || opt;
    select.append(h("option", { value: opt, text: label }));
  }
  select.value = value != null && value !== "" ? value : "";
  select.addEventListener("change", () => onChange(select.value === "" ? null : select.value));
  if (!spec.other_allowed) return select;
  const otherInput = h("input", { class: "input field-other hidden", type: "text" });
  const otherBtn = h("button", {
    class: "chip-choice chip-other", type: "button", "aria-label": spec.label,
    onClick: () => {
      otherInput.classList.toggle("hidden");
      if (!otherInput.classList.contains("hidden")) otherInput.focus();
    },
  }, icon("pen-line"));
  otherInput.addEventListener("input", () => onChange(otherInput.value));
  return h("div", { class: "select-with-other" }, select, otherBtn, otherInput);
}

// Phase 28 (28-03, SU-02, 28-UI-SPEC §4): `spec.max_select` отсутствует/`null` — поведение
// ЦЕЛИКОМ прежнее (та же разметка, никакого счётчика/дизейбла) — существующие мультивыборы
// (work_format и т.п.) не меняются ни на байт. При заданном лимите — строка-счётчик над
// чекбоксами (`spec.limit_counter_text`, {selected}/{max} подставляются на каждый тап) и
// тихий дизейбл НЕвыбранных чекбоксов по достижении лимита (уже выбранные остаются
// кликабельны — снять выбор можно всегда). Никакого alert/toast на веб-поверхности (A6
// 28-UI-SPEC): канал диктует форму обратной связи, лимит на сервере один и тот же.
// Приёмка 17.09 (находка 2/3): `spec.min_select` (сервер, `reg_engine.multi_min_select`) —
// то же самое единственное правило, что уже правит V2-мультивыбор (`form_types.js::
// multiChips`), применённое к легаси-контролу (веб-настройки его не видят вовсе — там
// `settingSpec()` не публикует это поле, `minSelect` остаётся 0, поведение админки не меняется
// ни на байт). Контрол теперь возвращает объект `{control, footerLabel, disabled,
// onFooterChange}` — тот же контракт, что уже понимает `field()`/`drawStep()` для V2-типов
// (план 30-03/30-04), второй копии проводки главной кнопки не заводим.
function multiControl(h, spec, value, onChange) {
  const chosen = new Set(Array.isArray(value) ? value : []);
  const maxSelect = typeof spec.max_select === "number" ? spec.max_select : null;
  const minSelect = typeof spec.min_select === "number" ? spec.min_select : 0;
  const counter = maxSelect != null
    ? h("p", { class: "label-role multi-limit-counter", "aria-live": "polite" })
    : null;
  const rows = [];
  const box = h("div", { class: "choice-grid", role: "group", "aria-label": spec.label });
  let footerCb = null;

  function footerState() {
    return chosen.size < minSelect
      ? { label: spec.pick_min_text || null, disabled: true }
      : { label: null, disabled: false };
  }
  function notifyFooter() {
    if (!footerCb) return;
    const s = footerState();
    footerCb(s.label, s.disabled);
  }

  function renderCounter() {
    if (!counter) return;
    counter.textContent = String(spec.limit_counter_text || "")
      .replace("{selected}", String(chosen.size))
      .replace("{max}", String(maxSelect));
  }

  function renderDisabled() {
    if (maxSelect == null) return;
    const atLimit = chosen.size >= maxSelect;
    for (const row of rows) {
      const disable = atLimit && !chosen.has(row.opt);
      row.cb.disabled = disable;
      row.label.classList.toggle("is-limit-disabled", disable);
    }
  }

  for (const opt of spec.options || []) {
    const cb = h("input", { type: "checkbox" });
    cb.checked = chosen.has(opt);
    const label = h("label", { class: "check" }, cb, h("span", { text: opt }));
    cb.addEventListener("change", () => {
      if (cb.checked) chosen.add(opt); else chosen.delete(opt);
      renderCounter();
      renderDisabled();
      notifyFooter();
      onChange(Array.from(chosen));
    });
    rows.push({ opt, cb, label });
    box.append(label);
  }
  renderCounter();
  renderDisabled();

  // Phase 28 (28-08, SU-08, 28-UI-SPEC §8): подписи, отмеченные РАНЬШЕ и отсутствующие в
  // текущем `spec.options` (набор вариантов вопроса поменялся — `options_from_step`), не
  // выбрасываются молча: отдельная строка-чип с пометкой сервера (`spec.stale_option_text`,
  // D-13 — во фронте своего текста нет) и крестиком. Список стабилен на сессию редактирования
  // (обычные `multi` его не заполняют вовсе — сервер уже фильтрует закрытый набор).
  const staleList = Array.isArray(spec.stale_options) ? [...spec.stale_options] : [];
  let staleNodes = [];
  if (staleList.length) {
    function renderStale() {
      for (const node of staleNodes) if (node.remove) node.remove();
      staleNodes = [];
      for (const label of staleList) {
        if (!chosen.has(label)) continue;
        const removeBtn = h("button", {
          class: "chip-remove", type: "button", "aria-label": label,
          onClick: () => {
            chosen.delete(label);
            const idx = staleList.indexOf(label);
            if (idx !== -1) staleList.splice(idx, 1);
            renderStale();
            onChange(Array.from(chosen));
          },
        }, icon("x"));
        const row = h("label", { class: "check is-stale" },
          h("span", { text: label }),
          h("span", { class: "label-role", text: spec.stale_option_text || "" }),
          removeBtn,
        );
        staleNodes.push(row);
        box.append(row);
      }
    }
    renderStale();
  }

  const initial = footerState();
  return {
    control: counter ? h("div", { class: "multi-control" }, counter, box) : box,
    footerLabel: initial.label,
    disabled: initial.disabled,
    onFooterChange: (cb) => { footerCb = cb; notifyFooter(); },
  };
}

// Дропзона резюме: default (кнопка «upload») -> success (чип с именем файла + «✕») -> либо
// переключатель «ответить текстом» раскрывает textarea того же поля (UI-SPEC «Экран 5»).
// Прогресс/ошибка загрузки — забота вызывающего экрана (он владеет самим запросом
// POST /app/api/uploads); field() отдаёт сырой File через onChange, ничего не грузит сам
// (form.js не ходит в сеть — Reuse Contract).
//
// Фаза 22 (D-05): та же дропзона обслуживает photo/file реестра — settingSpec() выключает
// «ответить текстом» (spec.text_allowed=false), задаёт accept, а сохранённое значение
// показывается миниатюрой (spec.preview_url) либо именем (spec.display) — сырой file_id
// человеку не показывается (T-19-45). Состояния uploading/ошибка — setFieldState()
// с текстом из payload (узел progress отдаётся наверх).
function localPreviewUrl(file) {
  if (!file || typeof file.type !== "string" || !file.type.startsWith("image/")) return null;
  if (typeof URL === "undefined" || typeof URL.createObjectURL !== "function") return null;
  return URL.createObjectURL(file);
}

function fileControl(h, spec, value, onChange) {
  const textAllowed = spec.text_allowed !== false;
  // Квик 260912-l53 (задача 2): после «×» spec.display/spec.preview_url — уже НЕ правда
  // (та же спека, полученная до клика, ещё несёт подпись удалённого файла), а свежий ответ
  // сервера (screens/form.js::removeResume) придёт только после сетевого PATCH — экран
  // обязан перестать врать НЕМЕДЛЕННО, не дожидаясь его. Флаг живёт в замыкании, как
  // textAllowed — никакой сети в form.js не появляется (Reuse Contract).
  let cleared = false;
  const input = h("input", { type: "file", class: "hidden", accept: spec.accept || ".pdf,.doc,.docx" });
  // Живой прогон 16.09 (п.1): кнопка загрузки была только иконкой — делегат не понимал, что
  // это кнопка загрузки файла. `spec.upload_button_text` кладёт ТОЛЬКО reg_engine.step_spec()
  // (шаг "resume") — settingSpec() (веб-настройки, тот же control при spec.text_allowed=false)
  // его не публикует, поле там просто отсутствует, и кнопка остаётся байт-в-байт прежней
  // (иконка + aria-label=spec.label, ничего не сломано).
  const trigger = h("button", {
    class: "btn secondary dropzone-trigger", type: "button",
    "aria-label": spec.upload_button_text || spec.label, onClick: () => input.click(),
  }, icon(spec.type === "photo" ? "image" : "upload"),
    spec.upload_button_text ? h("span", { text: spec.upload_button_text }) : null);
  const preview = h("img", { class: "dropzone-preview hidden", alt: "" });
  const status = h("span", { class: "dropzone-status" });
  const progress = h("span", { class: "dropzone-progress hidden", "aria-live": "polite" });
  const remove = h("button", {
    class: "btn ghost dropzone-remove hidden", type: "button", "aria-label": spec.label,
    onClick: () => { cleared = true; onChange(null); paint(null); },
  }, icon("x"));
  const textarea = textAllowed ? h("textarea", { class: "input hidden", rows: "4" }) : null;
  // Живой прогон 16.09 (п.1): «ответить текстом» была только иконкой pen-line — делегат не
  // понимал, что это переключатель на текстовый ответ. `spec.text_button_text` — тот же
  // reg_engine.step_spec()-only приём, что upload_button_text выше (settingSpec() его не
  // публикует; впрочем, для этой кнопки не важно — она и так рисуется, только когда
  // textAllowed, а веб-настройки всегда идут с text_allowed:false).
  // Приёмка 09.10: в развилке резюме дропзона — подмена шага веткой «файл», и поле текста
  // внутри неё оставляло тип «файл» — подача отбивалась «Файл ещё не загрузился». Экран
  // передаёт `spec.__onWriteText` — переход на ветку «текст» (тот же, что кнопка развилки);
  // без него (режим «файл или текст») кнопка, как раньше, раскрывает поле.
  const toggleText = textAllowed ? h("button", {
    class: "btn ghost dropzone-toggle-text", type: "button",
    "aria-label": spec.text_button_text || spec.label,
    onClick: () => {
      if (typeof spec.__onWriteText === "function") spec.__onWriteText();
      else textarea.classList.toggle("hidden");
    },
  }, icon("pen-line"), spec.text_button_text ? h("span", { text: spec.text_button_text }) : null) : null;
  if (textarea) textarea.addEventListener("input", () => onChange({ text: textarea.value }));

  function paint(v) {
    const local = Boolean(v && v.name);
    // УАТ 10-11.09 (пункт 4): резюме файлом лежит не в основной колонке (`v` для него
    // пуст) — «уже сохранено» обязано считаться и по spec.display (подпись файла из
    // непустой колонки-компаньона), иначе загруженное резюме показывалось как «не заполнено».
    const stored = !local && !cleared && Boolean((v != null && v !== "") || spec.preview_url || spec.display);
    status.textContent = local ? v.name : (stored ? (spec.display || "") : "");
    const src = local ? localPreviewUrl(v) : (stored ? spec.preview_url : null);
    if (src) {
      // Локальный object URL нужен картинке только до декодирования — дальше он держал бы
      // копию файла в памяти до закрытия приложения.
      if (local) {
        const release = () => URL.revokeObjectURL(src);
        preview.addEventListener("load", release, { once: true });
        preview.addEventListener("error", release, { once: true });
      }
      preview.src = src;
      preview.classList.remove("hidden");
    } else {
      preview.removeAttribute("src");
      preview.classList.add("hidden");
    }
    remove.classList.toggle("hidden", !(local || stored));
    trigger.classList.toggle("hidden", local);
  }
  input.addEventListener("change", () => {
    const file = (input.files || [])[0];
    input.value = "";
    if (!file) return;
    cleared = false;
    onChange(file);
    paint(file);
  });
  paint(value);
  const control = h("div", { class: "dropzone" }, preview, trigger, status, progress, remove, input, toggleText, textarea);
  return { control, progress };
}

// Тумблер реестра (toggle, D-05/D-08, D-17 Task 1): визуал сегодняшних «настроек-лайт» —
// flatRow с классом check-row (ui.js), подписи состояний из spec.texts ({on, off} — реестр),
// не литералом. КОНТРОЛ САМ красит своё состояние по клику (оптимистично, до ответа сети) —
// `repaintRow` остаётся авторитетным ПОСЛЕ ответа сервера (перестраивает контрол заново через
// `paint(value)` в конструкторе); `control.paint(v)` снаружи (например, откат по ошибке
// сохранения в screens/settings.js::saveToggle) переигрывает визуал и синхронизирует
// внутренний `current`, чтобы следующий клик снова считал правильное «следующее» значение.
function isOn(v) {
  return v === true || v === "on";
}

function toggleControl(h, spec, value, onChange) {
  const texts = spec.texts || {};
  let current = value;
  const row = flatRow(h, {
    icon: "check", title: spec.label, trailing: "", cls: "check-row",
    onClick: () => {
      const next = isOn(current) ? "off" : "on";
      paint(next);
      // Приёмка 16.09: тумблер — один тап всегда даёт законченный ответ (и включение, и
      // выключение), commit ставится без условий, в отличие от чекбокса согласия выше.
      onChange(next, { commit: true });
    },
  });
  const trailing = row.querySelector(".flat-row-trailing");
  function paint(v) {
    current = v;
    const on = isOn(v);
    row.classList.toggle("on", on);
    row.setAttribute("aria-pressed", on ? "true" : "false");
    if (trailing) trailing.textContent = on ? (texts.on || "") : (texts.off || "");
  }
  row.paint = paint;
  paint(value);
  return row;
}

// Карточка согласия (pre-flow, не пронумерованный шаг мастера). Режим правки (locked, D-13) —
// забота setFieldState("disabled", …): чекбокс дизейблится и подпись даты согласия ставит
// вызывающий экран через payload, здесь — только структура.
function consentControl(h, spec, value, onChange) {
  const cb = h("input", { type: "checkbox" });
  cb.checked = Boolean(value);
  // Приёмка 16.09: постановка галки — законченный ответ (commit), снятие — нет (делегат ещё
  // может передумать и поставить обратно, второй тап «Далее» тогда остаётся за ним).
  cb.addEventListener("change", () => onChange(cb.checked, cb.checked ? { commit: true } : undefined));
  return h("div", { class: "consent-card" },
    icon("shield-check"),
    h("label", { class: "check" }, cb, h("span", { text: spec.label })),
  );
}

// Phase 28 (28-05, SU-04, 28-UI-SPEC §1): развилка резюме R1 — три равноправные full-width
// кнопки друг под другом (`.choice-stack`, не `.choice-chips` — подписи длинные, каждая ведёт
// в свою под-форму, не выбирает значение поля). Ни одна не accent'ом (см. app.css) — тап
// СРАЗУ вызывает onChange(code) — это переход, а не значение, ждущее «Дальше» (spec.type
// остаётся "resume-fork", вызывающий экран сам решает, что делать с onChange дальше — тот же
// контракт, что у остальных типов buildControl, никакой сетевой логики здесь).
function resumeForkControl(h, spec, value, onChange) {
  const box = h("div", { class: "choice-stack", role: "group", "aria-label": spec.label });
  for (const opt of spec.fork_options || []) {
    box.append(h("button", {
      class: "btn secondary", type: "button", "aria-label": labelText(opt.label),
      onClick: () => onChange(opt.code),
      // Lucide-иконка уже стоит слева — ведущий эмодзи подписи реестра не дублируем (в чате
      // подпись остаётся с эмодзи).
    }, icon(opt.icon), h("span", { text: labelText(opt.label) })));
  }
  return { control: box };
}

// Квик 27.09: одно правило «куда ведёт кнопка развилки резюме» на мастер и обзор правки.
// «Файл»/«Текстом» — клиентская подмена этого же шага (дропзона/поле текста), «Ссылка»/«Нет
// резюме» — сервер включает свои шаги (resume_link / mini_*). Код кнопки — это resume_type,
// а не ответ на вопрос: в значение поля он не кладётся никогда. Неизвестный код — null.
const RESUME_FORK_LOCAL_BRANCHES = new Set(["file", "text"]);
const RESUME_FORK_SERVER_BRANCHES = new Set(["link", "mini"]);

export function resumeForkPick(code) {
  if (RESUME_FORK_LOCAL_BRANCHES.has(code)) return { resumeType: code, localBranch: code, staysOnStep: true };
  if (RESUME_FORK_SERVER_BRANCHES.has(code)) return { resumeType: code, localBranch: null, staysOnStep: false };
  return null;
}

// Phase 28 (28-05, SU-04, 28-UI-SPEC §2): ссылка на резюме — обычный `url`-инпут + нейтральный
// маркер домена под полем (chip, ОБА случая — из вайтлиста и личный сайт — визуально
// ОДИНАКОВЫ, различаются только иконкой/текстом, A3 28-UI-SPEC: «не ошибка, а нейтральная
// пометка»). Сверка домена — на клиенте (`spec.link_whitelist` уже пришёл с шагом, без
// отдельного запроса); решение `link_verified` всё равно пересчитывает сервер на submit
// (T-28-04-01) — маркер здесь ТОЛЬКО подсказка (T-28-05-02).
function parseUrlHost(raw) {
  let url;
  try {
    url = new URL(String(raw || "").trim());
  } catch (_) {
    return null;
  }
  if (url.protocol !== "http:" && url.protocol !== "https:" || !url.hostname) return null;
  const host = url.hostname.toLowerCase();
  return host.startsWith("www.") ? host.slice(4) : host;
}

function urlControl(h, spec, value, onChange) {
  const input = h("input", { class: "input", type: "url", inputmode: "url", id: `f-${spec.key}` });
  input.value = value || "";
  const marker = h("p", { class: "resume-link-marker hidden", "aria-live": "polite" });
  let debounce = null;

  function paint() {
    const raw = input.value.trim();
    if (!raw) { marker.classList.add("hidden"); return; }
    const host = parseUrlHost(raw);
    if (!host) {
      marker.replaceChildren(h("span", { text: spec.invalid_hint_text || "" }));
      marker.classList.remove("hidden");
      marker.classList.add("is-error");
      return;
    }
    marker.classList.remove("is-error");
    const whitelist = (spec.link_whitelist || []).map((d) => String(d).toLowerCase());
    const verified = whitelist.includes(host);
    const template = verified ? spec.whitelist_hint_text : spec.other_hint_text;
    marker.replaceChildren(
      icon(verified ? "check-circle-2" : "circle"),
      h("span", { text: String(template || "").replace("{domain}", host) }),
    );
    marker.classList.remove("hidden");
  }

  input.addEventListener("input", () => {
    onChange(input.value);
    if (debounce) clearTimeout(debounce);
    debounce = setTimeout(paint, 300);
  });
  input.addEventListener("blur", paint);
  paint();
  return { control: input, extra: marker };
}

// Phase 30 (30-03, A2-01..A2-06, интерфейс 30-03-PLAN.md): ранний выход на новую ось типа.
// `spec.kind` публикуется БЕЗУСЛОВНО с плана 30-01 (вторая ось живёт рядом со старой, не
// заменяет её) — сам по себе он НЕ признак «рисуй по-новому». Признак — `spec.degraded_kind`
// (план 30-03 задача 4, `reg_engine.degrade_kind()`): при выключенном мастер-тумблере сервер
// всегда отдаёт `"legacy"`, и делегат не видит ни одного нового пикселя — свитч ниже
// (старая ось `spec.type`) остаётся ЕДИНСТВЕННЫМ путём рендера, байт-в-байт. Проверка на
// truthy `spec.degraded_kind` (а не только `!== "legacy"`) — до задачи 4 поле не публикуется
// вовсе, `undefined !== "legacy"` не должно включать новый путь раньше срока.
// Приёмка 15.09 (п.7 «при прикреплении резюме нет кнопки прикрепления файла»): у «Анкеты 2.0»
// нет своего контрола для дропзоны/развилки/календаря — `step_type_v2()` сводит их всех к
// `"text"`, и шаг «Резюме» рисовался ГОЛЫМ текстовым полем, без кнопки выбора файла. Эти типы
// поля мастер рисует прежними контролами и при включённой новой анкете: деградация типа
// (`degrade_kind`) отвечает за НОВЫЕ типы шага, а не за отмену уже существующих.
const V2_KEEPS_LEGACY_CONTROL = new Set([
  "file", "photo", "resume-fork", "date", "consent", "toggle", "list",
]);

function buildControl(h, spec, value, onChange) {
  if (spec.kind && spec.degraded_kind && spec.degraded_kind !== "legacy"
      && !V2_KEEPS_LEGACY_CONTROL.has(spec.type)) {
    return buildV2Control(h, spec, value, onChange, spec.flags || {});
  }
  switch (spec.type) {
    case "text":
      return textControl(h, spec, value, onChange, "text");
    case "textarea":
      return textareaControl(h, spec, value, onChange);
    case "phone":
      return textControl(h, spec, value, onChange, "tel", "tel");
    case "email":
      return textControl(h, spec, value, onChange, "email", "email");
    case "url":
      return urlControl(h, spec, value, onChange);
    case "resume-fork":
      return resumeForkControl(h, spec, value, onChange);
    case "int":
      return intControl(h, spec, value, onChange);
    case "date":
      return dateControl(h, spec, value, onChange);
    case "choice-chips":
      return choiceChips(h, spec, value, onChange);
    case "select":
      return { control: selectControl(h, spec, value, onChange) };
    case "multi":
      return multiControl(h, spec, value, onChange);
    case "yesno":
      return choiceChips(h, { ...spec, options: spec.options && spec.options.length ? spec.options : [] }, value, onChange);
    case "file":
      return fileControl(h, spec, value, onChange);
    case "consent":
      return { control: consentControl(h, spec, value, onChange) };
    // Типы реестра настроек (фаза 22, D-05) — у анкеты их нет.
    case "toggle":
      return { control: toggleControl(h, spec, value, onChange) };
    case "photo":
      // Список расширений, а не MIME-маска image со звёздочкой: слэш-звёздочка внутри
      // строки читается сторожем тестов как начало блочного комментария.
      return fileControl(h, { ...spec, accept: spec.accept || ".jpg,.jpeg,.png,.webp", text_allowed: false }, value, onChange);
    case "list":
      return { control: listChips(h, { values: value, onChange, placeholder: spec.placeholder || "" }) };
    default:
      return textControl(h, spec, value, onChange, "text");
  }
}

/**
 * Рендер одного поля анкеты по контракту reg_engine.step_spec(): `.field` (label сверху,
 * контрол по spec.type, опциональный счётчик символов, зона инлайн-ошибки с
 * aria-live="polite"). Тот же вызов обслуживает и анкету (план 21-11), и веб-настройки
 * (фаза 22, Reuse Contract) — рендерер не переписывается по экранам, только расширяется
 * switch на новые типы (toggle/photo/list).
 * @param {(tag: string, attrs?: object, ...children: any[]) => HTMLElement} h
 * Фаза 22: `spec.help` (подсказка реестра) рисуется под подписью всегда (A5 22-UI-SPEC);
 * у `toggle` подпись живёт внутри строки-тумблера, отдельный label скрыт. Узлы `label`/`help`
 * отдаются в `_nodes`, чтобы экран мог подменить их детей подсветкой `highlightMatch()`.
 * @param {{key: string, type: string, label: string, help?: string, options?: string[], other_allowed?: boolean, max_len?: number}} spec
 * @param {*} value
 * @param {(v: *) => void} onChange
 */
export function field(h, spec, value, onChange) {
  const badge = h("span", { class: "chip accent-soft field-badge hidden" },
    icon("refresh-cw"), h("span", { class: "field-badge-text" }));
  const label = h("label", { text: spec.label, for: `f-${spec.key}`, class: spec.type === "toggle" ? "hidden" : null });
  const labelRow = h("div", { class: "field-label-row" }, label, badge);
  const help = spec.help ? h("p", { class: "field-help label-role", text: spec.help }) : null;
  const { control, extra, progress, footerLabel, disabled, onFooterChange } = buildControl(h, spec, value, onChange);
  const placeholder = h("p", { class: "field-not-set hidden" });
  const errorZone = h("p", { class: "field-error hidden", "aria-live": "polite" });

  const wrap = h("div", { class: "field", "data-key": spec.key, "data-type": spec.type },
    labelRow, help, control, extra, placeholder, errorZone,
  );
  wrap._nodes = {
    control,
    badge,
    badgeText: badge.querySelector(".field-badge-text"),
    placeholder,
    errorZone,
    label,
    help,
    progress: progress || null,
    // Phase 30 (30-03/30-04): состояние главной кнопки мастера для типов v2 (`buildV2Control`
    // возвращает их, легаси-типы отдают `undefined` -> null/false, поведение не меняется).
    // `onFooterChange` — подписка на дальнейшие изменения (счётчик multi, распознанная
    // ссылка) без полной перерисовки шага (`screens/form.js::drawStep`, план 30-04).
    footerLabel: footerLabel || null,
    footerDisabled: !!disabled,
    onFooterChange: onFooterChange || null,
  };
  return wrap;
}

function setControlDisabled(control, disabled) {
  if (!control) return;
  if ("disabled" in control) control.disabled = disabled;
  if (typeof control.querySelectorAll === "function") {
    control.querySelectorAll("input, select, textarea, button").forEach((node) => { node.disabled = disabled; });
  }
}

/**
 * Переключает состояние уже отрисованного `field()` (21-UI-SPEC.md § «Матрица состояний»):
 * default/focus/error/disabled/updated-in-chat/not-set. `focus` — не отдельная ветка, целиком
 * на CSS `:focus-visible`. Никаких новых DOM-узлов не создаёт — только показывает/прячет и
 * заполняет текстом узлы, уже построенные `field()`; весь человеческий текст приходит
 * параметром `payload.text` (сервер/реестр), не литералом.
 * Фаза 22: `uploading` — загрузка photo/file реестра в полёте (контрол заблокирован, текст
 * прогресса из `payload.text` в узле progress дропзоны); ошибка загрузки — обычный `error`,
 * дропзона остаётся кликабельной для повтора.
 * @param {HTMLElement} el - узел, возвращённый field()
 * @param {"default"|"error"|"disabled"|"updated-in-chat"|"not-set"|"uploading"} state
 * @param {{text?: string}} [payload]
 */
export function setFieldState(el, state, payload) {
  const nodes = (el && el._nodes) || {};
  const data = payload || {};
  el.classList.remove("is-error", "is-disabled", "is-updated", "is-not-set", "is-uploading");
  if (nodes.errorZone) { nodes.errorZone.textContent = ""; nodes.errorZone.classList.add("hidden"); }
  if (nodes.badge) nodes.badge.classList.add("hidden");
  if (nodes.placeholder) { nodes.placeholder.textContent = ""; nodes.placeholder.classList.add("hidden"); }
  if (nodes.progress) { nodes.progress.textContent = ""; nodes.progress.classList.add("hidden"); }
  setControlDisabled(nodes.control, false);

  if (state === "error") {
    el.classList.add("is-error");
    if (nodes.errorZone) { nodes.errorZone.textContent = data.text || ""; nodes.errorZone.classList.remove("hidden"); }
  } else if (state === "disabled") {
    el.classList.add("is-disabled");
    setControlDisabled(nodes.control, true);
  } else if (state === "updated-in-chat") {
    el.classList.add("is-updated");
    if (nodes.badge) {
      nodes.badge.classList.remove("hidden");
      if (nodes.badgeText) nodes.badgeText.textContent = data.text || "";
    }
  } else if (state === "not-set") {
    el.classList.add("is-not-set");
    if (nodes.placeholder) { nodes.placeholder.textContent = data.text || ""; nodes.placeholder.classList.remove("hidden"); }
  } else if (state === "uploading") {
    el.classList.add("is-uploading");
    setControlDisabled(nodes.control, true);
    if (nodes.progress) { nodes.progress.textContent = data.text || ""; nodes.progress.classList.remove("hidden"); }
  }
  // "default" — сброс выше уже достаточен.
}

// ── dirty/diff, confirm-box (Task 2) ───────────────────────────────────────────────────

/**
 * Локальное состояние формы поверх черновика: какие колонки правились локально (dirty), какой
 * патч отправлять (только изменённые), как подмешать пришедшие с сервера значения не перетирая
 * то, что человек правит прямо сейчас (D-19, `keepDirty`).
 * @param {Array<{column: string}>} specs
 * @param {Record<string, *>} values
 */
export function createFormState(specs, values) {
  const base = { ...(values || {}) };
  const current = { ...(values || {}) };
  const dirty = new Set();
  // D9 (quick 260904-de4): правка, которую уже применил сервер (файл резюме — загружен через
  // POST /uploads?target=resume, значение лежит в черновике), — это dirty ДЛЯ КНОПКИ
  // «Отправить изменения», но НЕ дельта для PATCH: повторная отправка текстом затёрла бы
  // файл. Отдельный набор, а не общий `dirty`, — collectPatch() не должен видеть эти колонки.
  const serverDirty = new Set();

  function isDirty(column) {
    return dirty.has(column) || serverDirty.has(column);
  }
  function markServerDirty(column) {
    serverDirty.add(column);
  }
  function setValue(column, v) {
    current[column] = v;
    dirty.add(column);
  }
  function collectPatch() {
    const patch = {};
    for (const column of dirty) patch[column] = current[column];
    return patch;
  }
  // D-19: чужие правки из чата подмешиваются в base/current, НО не в поля, которые дельгат
  // правит прямо сейчас (keepDirty=true, дефолт) — возвращает список колонок, реально
  // подменённых (для setFieldState("updated-in-chat", …) на стороне экрана). Проверяет только
  // `dirty` (не `serverDirty`): столбец, только что записанный сервером (файл), обязан принять
  // свежее значение сервера, а не защищаться как «своя локальная» правка.
  function applyServer(fresh, opts) {
    const keepDirty = !opts || opts.keepDirty !== false;
    const updated = [];
    for (const [column, v] of Object.entries(fresh || {})) {
      if (keepDirty && dirty.has(column)) continue;
      if (base[column] !== v) updated.push(column);
      base[column] = v;
      current[column] = v;
    }
    return updated;
  }
  function reset() {
    dirty.clear();
    serverDirty.clear();
    for (const column of Object.keys(base)) current[column] = base[column];
  }
  function value(column) {
    return current[column];
  }

  return { specs: specs || [], isDirty, markServerDirty, setValue, collectPatch, applyServer, reset, value, base, current };
}

/**
 * Строки «Было: {X}» + бейдж «изменено» под каждым локально изменённым полем (обзор правки,
 * D-26, UI-SPEC «Экран 7»). Подписи — параметром `labels` (реестр), не литералом.
 * @param {*} h
 * @param {Record<string,*>} base
 * @param {Record<string,*>} current
 * @param {{changedBadgeText?: string, wasPrefix?: string}} labels
 */
export function diffView(h, base, current, labels) {
  const box = h("div", { class: "diff-view" });
  const l = labels || {};
  for (const [column, from] of Object.entries(base || {})) {
    const to = current ? current[column] : undefined;
    if (to === undefined || to === from) continue;
    box.append(h("div", { class: "diff-row" },
      l.changedBadgeText ? h("span", { class: "chip accent", text: l.changedBadgeText }) : null,
      h("p", { class: "label-role diff-was" }, `${l.wasPrefix || ""}${from == null ? "" : String(from)}`),
    ));
  }
  return box;
}

/**
 * Обобщение существующего `.confirm-box` (task_edit.js/settings.js) — все три надписи приходят
 * снаружи (сервер/реестр), как в settings.js::openConfirm. Возвращает узел с методами
 * open()/close() поверх готовой разметки.
 * @param {*} h
 * @param {{text?: string, confirmText?: string, cancelText?: string, onConfirm?: () => void, onCancel?: () => void}} opts
 */
export function confirmBox(h, opts) {
  const o = opts || {};
  const box = h("div", { class: "confirm-box hidden" },
    h("p", { text: o.text || "" }),
    h("button", { class: "btn danger", type: "button", text: o.confirmText || "", onClick: () => { if (o.onConfirm) o.onConfirm(); } }),
    h("button", {
      class: "btn ghost", type: "button", text: o.cancelText || "",
      onClick: () => { box.classList.add("hidden"); if (o.onCancel) o.onCancel(); },
    }),
  );
  box.open = () => box.classList.remove("hidden");
  box.close = () => box.classList.add("hidden");
  return box;
}

// Список-чипы (построены в 21, потребитель — фаза 22, WEB-SET-01: у анкеты нет type=list
// шагов). Добавление — Enter, запятая, «;»-разделитель при вставке (память проекта
// «telegram-enter-send-trap» — списки обязаны принимать «;» как разделитель).
export function listChips(h, opts) {
  const o = opts || {};
  let items = Array.isArray(o.values) ? [...o.values] : [];
  const input = h("input", { class: "input", type: "text", placeholder: o.placeholder || "" });
  const box = h("div", { class: "list-chips" });

  function parts(raw) {
    return String(raw || "").split(/[,;\n]/).map((s) => s.trim()).filter(Boolean);
  }

  // Кнопка Telegram может сработать до blur. Сразу сообщаем форме и последний
  // набранный пункт, но при наборе не трогаем DOM и положение курсора.
  function emit() {
    if (o.onChange) o.onChange([...items, ...parts(input.value)]);
  }
  input.addEventListener("input", emit);

  function paint() {
    // Не вынимаем input из DOM, иначе Enter сбрасывает фокус и клавиатуру.
    if (!input.parentNode) box.append(input);
    while (box.firstChild !== input) box.firstChild.remove();
    items.forEach((v, idx) => box.insertBefore(h("span", { class: "chip list-chip" },
      h("span", { text: v }),
      h("button", {
        class: "chip-remove", type: "button", "aria-label": v,
        onClick: () => { items.splice(idx, 1); paint(); emit(); },
      }, icon("x")),
    ), input));
  }

  function addFromText(raw) {
    items.push(...parts(raw));
  }

  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === "," || e.key === ";") {
      e.preventDefault();
      addFromText(input.value);
      input.value = "";
      paint();
      emit();
    }
  });
  input.addEventListener("paste", (e) => {
    const clip = e.clipboardData || window.clipboardData;
    const text = clip ? clip.getData("text") : "";
    if (text && /[,;\n]/.test(text)) {
      e.preventDefault();
      addFromText(input.value);
      addFromText(text);
      input.value = "";
      paint();
      emit();
    }
  });

  paint();
  return box;
}

// ── settingSpec: элемент ответа settings/all → spec для field() (фаза 22, D-05) ──────────

// Порог A2 22-UI-SPEC: текст с max_len выше этого — textarea с автовысотой (у анкеты то же
// деление: 200 у ФИО против 1000/4000 у свободных текстов).
const SETTING_TEXT_INPUT_MAX_LEN = 200;
// Порог A3 21-UI-SPEC: enum до 4 вариантов — сегмент чипов, больше — нативный select.
const SETTING_CHIPS_MAX_OPTIONS = 4;

function isLongSettingText(item) {
  if (item.max_len) return item.max_len > SETTING_TEXT_INPUT_MAX_LEN;
  // Шаблонные/HTML-тексты бота без лимита (item.html) — многострочные по природе.
  return Boolean(item.html);
}

function isMultilineSettingText(item) {
  if (isLongSettingText(item)) return true;
  return [item.value, item.default].some((part) => typeof part === "string" && /[\r\n]/.test(part));
}

export function fitTextareas(root) {
  if (!root || typeof root.querySelectorAll !== "function") return;
  root.querySelectorAll("textarea.input--fit").forEach((area) => {
    if (typeof area._fitText === "function") area._fitText();
  });
}

// D-17 Task 1 — options ровно {"on","off"} (порядок неважен, значений ровно два).
function isOnOffEnum(options) {
  const opts = options || [];
  return opts.length === 2 && opts.includes("on") && opts.includes("off");
}

const SETTING_HELP_HIDDEN_TYPES = new Set(["toggle", "choice-chips", "select", "multi"]);

/**
 * Чистый адаптер «элемент ответа API настроек → spec для field()». Тип реестра → тип
 * рендера: text → textarea (растущее поле; без Enter, если значение — одна строка), enum → choice-chips/select
 * (порог 4), int/date/toggle/photo/file/list — один в один. label/help/options/max_len
 * переносятся как есть — ни одной подписи адаптер не сочиняет (D-13): тексты состояний
 * тумблера (item.texts), display/preview_url файла, placeholder списка тоже приходят с сервера.
 * @param {{key: string, type: string, label: string, help?: string, options?: string[], max_len?: number, html?: boolean, texts?: {on?: string, off?: string}, display?: string, preview_url?: string, accept?: string, placeholder?: string}} item
 */
export function settingSpec(item) {
  const it = item || {};
  const spec = {
    key: it.key, type: "text", label: it.label, help: it.help, options: it.options,
    max_len: it.max_len,
    // UAT 07.09 (T-d6t-05): подписи вариантов enum (реестр settings_schema.option_labels) —
    // choiceChips/selectControl рисуют их вместо кода, data-value/onChange остаются кодом.
    option_labels: it.option_labels,
  };
  switch (it.type) {
    case "text":
      // Свободный текст — то же растущее поле, и короткое название тоже. Одна логическая
      // строка не принимает Enter: автоперенос не должен стать символом в значении.
      spec.type = "textarea";
      spec.fit = true;
      if (!isMultilineSettingText(it)) spec.single_line = true;
      break;
    case "enum":
      // D-17 Task 1 (владелец 03.09): enum ровно с options ["on","off"] — тот же тумблер-
      // слайдер, что настоящий тип "toggle" (reg_q_*), а не chip-кнопки "on"/"off": человеку
      // это один и тот же вопрос «включено или нет», два разных контрола для него сбивали с
      // толку («настройки как будто разные»). Опасные ключи (registration_mode и т.п. сюда
      // не попадают: у них options — НЕ ["on","off"]) confirm-flow не теряют — экран решает
      // это по item.confirm_text, не по типу контрола.
      spec.type = isOnOffEnum(it.options)
        ? "toggle"
        : (it.options || []).length <= SETTING_CHIPS_MAX_OPTIONS ? "choice-chips" : "select";
      break;
    case "int":
    case "date":
    case "toggle":
    case "photo":
    case "file":
    // Quick 260906-6xe: сервер отдаёт закрытый набор `multi` ПОДПИСЯМИ (options/value/
    // default — уже человеческий текст, кодов шагов JS не видит и не собирает, CLAUDE.md).
    // buildControl уже умеет case "multi" (multiControl — те же чекбоксы, что у анкеты).
    case "multi":
      spec.type = it.type;
      break;
    case "list":
      // Phase 28 (28-08, SU-08, A5, 28-UI-SPEC §8): `list` с атрибутом `options_from_step`
      // (динамический набор — актуальные подписи резолвит сервер в `options`) рисуется
      // ТЕМИ ЖЕ чекбокс-строками, что закрытый `multi` (`multiControl`), не текстовым полем
      // списка — компонент один, источник вариантов новый. Обычный `list` (без атрибута —
      // *_options и т.п.) не меняется ни на байт.
      spec.type = it.options_from_step ? "multi" : "list";
      break;
    default:
      break;
  }
  if (spec.type === "toggle") spec.texts = it.texts;
  if (spec.type === "photo" || spec.type === "file") {
    spec.display = it.display;
    spec.preview_url = it.preview_url;
    spec.accept = it.accept;
    spec.text_allowed = false;
  }
  if (spec.type === "list") spec.placeholder = it.placeholder;
  if (spec.type === "multi") {
    spec.stale_options = it.stale_options;
    spec.stale_option_text = it.stale_option_text;
  }
  // Приёмка 16.09 (владелец): серые пояснения у настроек, где значение ВЫБИРАЮТ (тумблер,
  // варианты), лишние — подпись и варианты говорят сами за себя. У полей, куда значение
  // печатают, подсказка с примером формата остаётся. Анкету делегата это не трогает.
  if (SETTING_HELP_HIDDEN_TYPES.has(spec.type)) spec.help = null;
  return spec;
}

// ── headless-утилиты для фазы 22 (поиск/свёртка группы, без DOM) ─────────────────────────

// Нестрогий поиск по реестру (WEB-SET-02, D-15б/в), своим кодом без внешних библиотек:
// подпись + подсказка + синонимы с сервера (search_terms — словарь во фронте не живёт, D-13)
// + текущее отображаемое значение; нижний регистр, ё=е; запрос режется на слова, совпасть
// должны ВСЕ (AND); слово совпадает по префиксу слова кандидата, а с 5 символов — ещё и с
// одной опечаткой (Левенштейн ≤ 1, ранний выход — T-22-10: 255 ключей на каждый keystroke).

// Опечатка допускается только у слов от этой длины — короче слишком много ложных попаданий.
const SEARCH_FUZZY_MIN_LEN = 5;
const SEARCH_INFIX_MIN_LEN = 4;
// Подсказка при нуле результатов (D-15в): ближайшие слова по тому же расстоянию, порог 2.
const SEARCH_SUGGEST_MAX_DISTANCE = 2;
const SEARCH_SUGGEST_MIN_WORD_LEN = 3;
const SEARCH_SUGGEST_DEFAULT_LIMIT = 3;

function normalizeSearch(s) {
  // U+0451 (ё) -> U+0435 (е) кодовыми точками, не литералом кириллицы (D-25, сторож
  // test_form_js_has_no_human_text_literals сканирует ВСЕ строковые литералы файла).
  // Обе замены сохраняют длину строки — индексы токенов годятся для подсветки оригинала.
  return String(s == null ? "" : s).toLowerCase().replace(/\u0451/g, "\u0435");
}

const SEARCH_WORD_RE = /[\p{L}\p{N}]+/gu;

// Слова текста с позициями в исходной строке.
function searchTokens(text) {
  const out = [];
  const norm = normalizeSearch(text);
  for (const m of norm.matchAll(SEARCH_WORD_RE)) {
    out.push({ word: m[0], start: m.index, end: m.index + m[0].length });
  }
  return out;
}

function searchQueryWords(query) {
  return searchTokens(query).map((t) => t.word);
}

// Расстояние Левенштейна ≤ 1? Один проход с ранним выходом: расхождение длин больше единицы
// отсекается сразу, дальше сравниваются хвосты после первого несовпадения.
function withinOneEdit(a, b) {
  if (a === b) return true;
  const la = a.length;
  const lb = b.length;
  if (Math.abs(la - lb) > 1) return false;
  const n = Math.min(la, lb);
  let i = 0;
  while (i < n && a[i] === b[i]) i++;
  if (la === lb) return a.slice(i + 1) === b.slice(i + 1);
  if (la > lb) return a.slice(i + 1) === b.slice(i);
  return a.slice(i) === b.slice(i + 1);
}

// Совпадение слова запроса с одним словом кандидата: сначала префикс, затем — только для
// слов от SEARCH_FUZZY_MIN_LEN и только если префикс не сработал — одна опечатка против слова
// целиком или его префикса той же длины. Возвращает длину совпавшего отрезка (0 — мимо).
function matchSearchWord(q, word) {
  if (word.startsWith(q)) return q.length;
  if (q.length >= SEARCH_INFIX_MIN_LEN && word.includes(q)) return q.length;
  if (q.length >= SEARCH_FUZZY_MIN_LEN) {
    if (withinOneEdit(q, word)) return word.length;
    if (word.length > q.length && withinOneEdit(q, word.slice(0, q.length))) return q.length;
  }
  return 0;
}

// Токены полей элемента; кэш по объекту элемента — массив от экрана между нажатиями клавиш
// один и тот же, токенизировать 255 ключей заново на каждую букву незачем.
const searchWordsCache = new WeakMap();

function searchFieldWords(item) {
  const it = item || {};
  const cacheable = typeof item === "object" && item !== null;
  if (cacheable && searchWordsCache.has(item)) return searchWordsCache.get(item);
  const terms = Array.isArray(it.search_terms) ? it.search_terms : [it.search_terms || ""];
  const value = it.display != null ? it.display : it.value;
  const valueText = Array.isArray(value) ? value.join(" ") : (value == null ? "" : String(value));
  const words = {
    label: searchTokens(it.label),
    help: searchTokens(it.help != null ? it.help : it.prompt),
    terms: searchTokens(terms.join(" ")),
    phrases: new Set(terms.map((term) => searchQueryWords(term).join(" "))),
    value: searchTokens(valueText),
  };
  if (cacheable) searchWordsCache.set(item, words);
  return words;
}

/**
 * Нестрогий поиск по элементам реестра (контракт D-15б). Пустой запрос — все элементы в
 * исходном порядке. Возвращает `{item, ranges}`: `ranges.label` — совпавшие отрезки
 * `[start, end)` в подписи, `ranges.help` — в подсказке (только для слов, не найденных в
 * подписи); совпадения по синонимам/значению отрезков не дают. Подсветку по `ranges` рисует
 * вызывающий код через highlightMatch(). Цельные фразы выше отдельных совпадений, при
 * равенстве оценок сохраняется исходный порядок.
 * @param {Array<{label?: string, help?: string, prompt?: string, search_terms?: string[], value?: *, display?: string}>} items
 * @param {string} query
 * @returns {Array<{item: object, ranges: {label: number[][], help: number[][]}}>}
 */
export function searchFilter(items, query) {
  const list = items || [];
  const words = searchQueryWords(query);
  if (!words.length) {
    return String(query ?? "").trim() ? [] : list.map((item) => ({ item, ranges: { label: [], help: [] } }));
  }
  const phrase = words.join(" ");
  const scored = [];
  for (const item of list) {
    const fields = searchFieldWords(item);
    const ranges = { label: [], help: [] };
    let score = 0;
    for (const q of words) {
      let best = 0;
      const hadLabel = ranges.label.length;
      for (const [field, weight] of [["label", 3], ["terms", 2], ["help", 1], ["value", 0]]) {
        for (const t of fields[field]) {
          const length = matchSearchWord(q, t.word);
          if (!length) continue;
          best = Math.max(best, weight + (q === t.word ? 3 : 0), 1);
          if (field === "label" || (field === "help" && ranges.label.length === hadLabel)) {
            const start = t.start + Math.max(0, t.word.indexOf(q));
            ranges[field].push([start, start + length]);
          }
        }
      }
      if (!best) { score = 0; break; }
      score += best;
    }
    if (!score) continue;
    const wholePhrase = words.length > 1
      && (fields.phrases.has(phrase) || fields.label.map((t) => t.word).join(" ") === phrase);
    scored.push({ item, ranges, score, wholePhrase });
  }
  scored.sort((a, b) => Number(b.wholePhrase) - Number(a.wholePhrase) || b.score - a.score);
  return scored.map(({ item, ranges }) => ({ item, ranges }));
}

/**
 * Подпись с подсветкой совпадений — массив детей для h(): обычные отрезки строками
 * (textContent), совпавшие — h("mark"). Пересекающиеся отрезки склеиваются. Разметка
 * строкой не собирается (T-22-03: в подписи может оказаться ввод менеджера).
 * @param {*} h
 * @param {string} text
 * @param {number[][]} ranges - отрезки [start, end) из searchFilter()
 */
export function highlightMatch(h, text, ranges) {
  const s = text == null ? "" : String(text);
  const sorted = (ranges || [])
    .map(([a, b]) => [Math.max(0, a), Math.min(s.length, b)])
    .filter(([a, b]) => b > a)
    .sort((x, y) => x[0] - y[0]);
  const merged = [];
  for (const r of sorted) {
    const last = merged[merged.length - 1];
    if (last && r[0] <= last[1]) last[1] = Math.max(last[1], r[1]);
    else merged.push([r[0], r[1]]);
  }
  const out = [];
  let pos = 0;
  for (const [a, b] of merged) {
    if (a > pos) out.push(s.slice(pos, a));
    out.push(h("mark", { text: s.slice(a, b) }));
    pos = b;
  }
  if (pos < s.length) out.push(s.slice(pos));
  return out;
}

// Ограниченное расстояние Левенштейна (порог max, ранний выход, когда вся строка матрицы
// выше порога). Зовётся только при нуле результатов — не на каждое нажатие клавиши.
function levenshteinBounded(a, b, max) {
  if (Math.abs(a.length - b.length) > max) return max + 1;
  let prev = [];
  for (let j = 0; j <= b.length; j++) prev.push(j);
  for (let i = 1; i <= a.length; i++) {
    const cur = [i];
    let rowMin = i;
    for (let j = 1; j <= b.length; j++) {
      const cost = a[i - 1] === b[j - 1] ? 0 : 1;
      const v = Math.min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost);
      cur.push(v);
      if (v < rowMin) rowMin = v;
    }
    if (rowMin > max) return max + 1;
    prev = cur;
  }
  return prev[b.length];
}

/**
 * Подсказка при нуле результатов (D-15в): до `limit` ближайших слов из подписей и синонимов
 * (по тому же расстоянию Левенштейна, порог 2; слово, начинающееся с запроса, ближе любой
 * опечатки), отсортированных по близости. Возвращает слова, не тексты — формулировку
 * «возможно, вы имели в виду» даёт реестр.
 * @param {Array<{label?: string, search_terms?: string[]}>} items
 * @param {string} query
 * @param {number} [limit]
 * @returns {string[]}
 */
export function suggestTerms(items, query, limit) {
  const words = searchQueryWords(query);
  const cap = limit == null ? SEARCH_SUGGEST_DEFAULT_LIMIT : limit;
  if (!words.length || cap <= 0) return [];
  const vocab = new Set();
  for (const item of items || []) {
    const it = item || {};
    for (const t of searchTokens(it.label)) vocab.add(t.word);
    for (const term of Array.isArray(it.search_terms) ? it.search_terms : []) {
      for (const t of searchTokens(term)) vocab.add(t.word);
    }
  }
  const scored = [];
  for (const w of vocab) {
    if (w.length < SEARCH_SUGGEST_MIN_WORD_LEN) continue;
    let best = Infinity;
    for (const q of words) {
      if (w === q) { best = Infinity; break; }
      const d = w.startsWith(q)
        ? (w.length - q.length) / (w.length + 1)
        : levenshteinBounded(q, w, SEARCH_SUGGEST_MAX_DISTANCE);
      if (d < best) best = d;
    }
    if (best <= SEARCH_SUGGEST_MAX_DISTANCE) scored.push([best, w]);
  }
  scored.sort((x, y) => x[0] - y[0] || (x[1] < y[1] ? -1 : (x[1] > y[1] ? 1 : 0)));
  return scored.slice(0, cap).map(([, w]) => w);
}

/**
 * Переключает свёртку группы настроек (WEB-SET-02) — чистая функция, возвращает НОВЫЙ объект
 * состояния (не мутирует `state`), чтобы вызывающий экран мог сравнивать ссылки при перерисовке.
 * @param {Record<string, boolean>} state
 * @param {string} groupCode
 */
export function groupCollapse(state, groupCode) {
  const next = { ...(state || {}) };
  next[groupCode] = !next[groupCode];
  return next;
}
