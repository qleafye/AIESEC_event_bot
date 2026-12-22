// Экран «🚀 Первая настройка» (квик 260915-4mu) — мастер ведёт менеджера по обязательным
// шагам первой настройки события, начиная с типа события (см. `miniapp/setup_wizard.py`
// и план квика для полного контекста решений владельца).
//
// Экран — ЧИСТЫЙ потребитель `form.js` (та же дисциплина, что `screens/settings.js`): ни
// одного собственного контрола по типу поля, ни одной надписи литералом — весь человеческий
// текст идёт из `payload.texts` (`GET /admin/setup`) и из полей ответа (label/help/hint/
// title). Запись — ТОЛЬКО существующий `POST /admin/settings/batch`, свой путь записи мастер
// не заводит (403/405 у `/admin/setup` на POST — сервер, не фронт).
//
// Своего состояния мастер не хранит (решение владельца, план п.6): источник правды —
// `bot_settings` через `GET /admin/setup` на каждый вход/после каждого сохранения. Индекс
// текущего шага — МОДУЛЬНАЯ переменная `currentKey` (тот же приём, что `pending` в
// `screens/settings.js`): переживает переход на `#/settings/form` по шагу-ссылке и обратно.

import { errorState, flatRow, labelText } from "../ui.js";
import { haptic } from "../motion.js";
import { MAX_SIDE_ASSET, shrinkPhoto } from "../photo_shrink.js";
import {
  field, setFieldState, settingSpec, confirmBox, fitTextareas,
  errorText, isAuthError as isAuthErrorBase,
} from "../form.js";

const AUTH_EXCEPT_REASONS = ["not_editable"];
function isAuthError(err) {
  return isAuthErrorBase(err, AUTH_EXCEPT_REASONS);
}

// Значение контрола (массив/файл-id/строка) -> строка для POST settings/batch — тот же
// маленький чистый хелпер, что `screens/settings.js::toBatchValue` (не экспортирован из
// form.js, дублирование по той же дисциплине, что у соседних экранов).
function toBatchValue(v) {
  if (v == null) return null;
  if (Array.isArray(v)) return v.join(";");
  return String(v);
}

// Переживает переход на #/settings/form (шаг-ссылка) и обратно — докстринг файла выше.
let currentKey = null;
let mode = "full";

// Дефолт реестра event_type — «forum». Явно сохранённый «Форум» поэтому тоже is_default,
// но шаг уже закрыт (step.done). Подсказку «предложено» и пустой чип оставляем только
// пока менеджер тип ещё не записал. Иначе «Назад» снова снимает выделение.
export function eventTypeFieldView(step, item) {
  const proposed = Boolean(
    step && step.key === "event_type" && item && item.is_default && !step.done,
  );
  return { proposed, shown: proposed || !item ? null : item.value };
}

export async function render(root, params, ctx) {
  const { h, api, navigate, setMainButton, me, tg } = ctx;

  let texts = {};
  let data = null;
  let busy = false;
  let assignmentChanged = false;
  const pending = new Map(); // key -> значение с контрола ТЕКУЩЕГО шага (сбрасывается со сменой шага)
  const fieldEls = new Map(); // key -> узел field() текущего шага (для setFieldState при errors)
  let confirmationKeys = null;

  const title = h("h1", {});
  const progressFill = h("div", { class: "wizard-progress-fill" });
  const progressBar = h("div", { class: "wizard-progress flush" }, progressFill);
  const progressNote = h("p", { class: "wizard-progress-note" });
  const progressRow = h("div", { class: "wizard-progress-row" }, progressBar, progressNote);
  const allStepsBtn = h("button", {
    class: "btn ghost", type: "button",
    onClick: () => { if (data && !busy && !assignmentChanged) stepList.classList.toggle("hidden"); },
  });
  const stepList = h("div", { class: "flat-list hidden" });
  const stateWrap = h("div");
  const body = h("div", { class: "wizard-step" });
  const pageMainBtn = h("button", { class: "btn", type: "button", onClick: () => goNext() });
  const backBtn = h("button", { class: "btn ghost", type: "button", onClick: () => goBack() });
  const skipBtn = h("button", { class: "btn ghost", type: "button", onClick: () => goSkip() });
  const footerActions = h("div", { class: "task-actions hidden" }, pageMainBtn, backBtn, skipBtn);
  let consequence = null;

  const stepConfirm = confirmBox(h, {
    onConfirm: () => {
      const keys = confirmationKeys;
      closeStepConfirm();
      if (keys) submitAndAdvance(keys);
    },
    onCancel: () => { confirmationKeys = null; updateMainButton(); },
  });
  function closeStepConfirm() {
    stepConfirm.close();
    confirmationKeys = null;
  }

  const toast = h("div", { class: "settings-toast chip off" }, h("span", {}));
  let toastTimer = null;
  function showToast(text) {
    if (!text) return;
    toast.querySelector("span").textContent = text;
    toast.classList.remove("off");
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(() => toast.classList.add("off"), 2400);
  }

  const routes = h("div", { class: "choice-chips" });
  const scope = h("p", { class: "label-role" });
  const cities = h("div", { class: "choice-chips" });
  root.append(title, routes, scope, cities, progressRow, allStepsBtn, stepList, stateWrap, body, footerActions, stepConfirm, toast);

  function requestSetup() {
    return api(mode === "city" ? "/admin/setup?mode=city" : "/admin/setup");
  }

  function choice(label, selected, pick) {
    return h("button", {
      type: "button", text: label, "aria-pressed": String(selected),
      class: "chip-choice" + (selected ? " chosen" : ""),
      onClick: () => { if (!selected) pick(); },
    });
  }

  function renderScope() {
    const local = mode === "city";
    routes.replaceChildren(
      choice(texts.full_mode_text, !local, () => changeScope("full")),
      choice(texts.city_mode_text, local, () => changeScope("city")),
    );
    scope.textContent = data.mode_hint || "";
    const header = data.city_header;
    const choices = header ? [...header.cities] : [];
    if (!local && header && header.can_select_all) {
      choices.unshift({ code: header.all_cities, label: header.all_cities_label });
    }
    cities.replaceChildren(...choices.map(({ code, label }) =>
      choice(label, header.selected === code, () => changeScope(mode, code))));
    const empty = !data.steps.length;
    progressRow.classList.toggle("hidden", empty);
    allStepsBtn.classList.toggle("hidden", empty);
    if (empty) {
      stepList.classList.add("hidden");
      footerActions.classList.add("hidden");
      body.replaceChildren();
      setMainButton(null);
    }
  }

  async function changeScope(nextMode, code) {
    if (busy || assignmentChanged) return;
    if (pending.size) { showToast(texts.unsaved_text); return; }
    busy = true;
    try {
      if (code) await api("/admin/settings/city", { method: "POST", body: { code } });
      mode = nextMode;
      currentKey = null;
      stepList.classList.add("hidden");
      setMainButton(null);
      await loadAndRender();
    } catch (err) {
      if (!isAuthError(err)) showToast(errorText(err, texts.error_toast_text || ""));
    } finally {
      busy = false;
      if (data && data.steps.length && currentKey) updateMainButton();
    }
  }

  function renderSkeleton() {
    const bars = Array.from({ length: 4 }, () => {
      const bar = h("div", { class: "card" });
      bar.style.height = "48px";
      bar.style.opacity = ".5";
      return bar;
    });
    stateWrap.replaceChildren(...bars);
  }

  function clearState() {
    stateWrap.replaceChildren();
  }

  function markerChip(step) {
    return h("span", {
      class: `chip field-state ${step.done ? "is-set" : "is-default"}`,
      text: step.done ? (texts.value_set_text || "") : (texts.value_default_text || ""),
    });
  }

  function renderStepList() {
    const rows = data.steps.map((step) => flatRow(h, {
      title: labelText(step.title),
      trailing: step.counts ? markerChip(step) : null,
      onClick: () => {
        if (busy || assignmentChanged) return;
        stepList.classList.add("hidden");
        currentKey = step.key;
        haptic("light");
        drawStep();
      },
    }));
    const hideRow = h("button", {
      type: "button", class: "flat-row", onClick: () => hideTile(),
    }, h("div", { class: "flat-row-body" },
      h("div", { class: "flat-row-title", text: texts.hide_tile_text || "" }),
      h("div", { class: "flat-row-meta", text: texts.hide_return_text || "" }),
    ));
    if (mode === "full") rows.push(hideRow);
    stepList.replaceChildren(...rows);
  }

  function renderProgress() {
    const pct = data.total ? Math.round((data.done_count / data.total) * 100) : 0;
    progressFill.style.width = `${pct}%`;
    progressNote.textContent = (texts.progress_note_text || "")
      .replace("{done}", String(data.done_count)).replace("{total}", String(data.total));
  }

  function currentStepIndex() {
    return data.steps.findIndex((s) => s.key === currentKey);
  }

  function currentMainLabel() {
    const idx = currentStepIndex();
    const step = idx >= 0 ? data.steps[idx] : null;
    const isLast = idx === data.steps.length - 1;
    if (pending.size && step && step.key === "event_type") return texts.save_continue_text || "";
    if (pending.size) return texts.save_next_text || "";
    return isLast ? (texts.done_text || "") : (texts.next_text || "");
  }

  function updateMainButton() {
    if (!data.steps.length) { setMainButton(null); return; }
    const label = currentMainLabel();
    pageMainBtn.textContent = label;
    const disabled = busy || assignmentChanged || confirmationKeys !== null;
    pageMainBtn.disabled = disabled;
    if (tg && tg.MainButton) setMainButton(label, goNext, { disabled });
  }

  function showPresetEffect(value) {
    if (!consequence) return;
    const key = {
      forum: "preset_forum_text",
      conference: "preset_conference_text",
      custom: "preset_custom_text",
      skillup: "preset_skillup_text",
    }[value];
    const text = key ? (texts[key] || "") : "";
    consequence.textContent = text;
    consequence.classList.toggle("hidden", !text);
  }

  // ── загрузка фото/файла реестра — тот же путь, что `screens/settings.js::handleFileUpload`
  // (POST /app/api/uploads?target=settings_asset), только без специализированных текстов
  // ошибки (у мастера один общий error_toast_text — узкий каркас, не полноценный экран
  // настроек). ────────────────────────────────────────────────────────────────────────────
  let uploadLimitsPromise = null;
  function getUploadLimits() {
    if (!uploadLimitsPromise) uploadLimitsPromise = api("/uploads/limits").catch(() => ({}));
    return uploadLimitsPromise;
  }
  const IMAGE_EXT_RE = /\.(jpe?g|png|webp)$/i;

  async function handleFileUpload(item, el, original) {
    if (item.type === "photo" && !(original.type || "").startsWith("image/") && !IMAGE_EXT_RE.test(original.name || "")) {
      setFieldState(el, "error", { text: texts.error_toast_text || "" });
      return;
    }
    // Фото-ключ ужимается на телефоне (photo_shrink.js, потолок 2560 — столько Telegram и
    // так хранит у фото), файл-ключ уходит как есть. Лимит — у того, что реально уйдёт.
    setFieldState(el, "uploading", { text: "" });
    const file = item.type === "photo" ? await shrinkPhoto(original, { maxSide: MAX_SIDE_ASSET }) : original;
    const limits = await getUploadLimits();
    if (limits.max_bytes && file.size > limits.max_bytes) {
      setFieldState(el, "error", { text: texts.error_toast_text || "" });
      return;
    }
    try {
      const form = new FormData();
      form.append("file", file, file.name);
      const res = await api("/uploads?target=settings_asset", { method: "POST", form });
      closeStepConfirm();
      pending.set(item.key, res.content);
      setFieldState(el, "default");
      updateMainButton();
    } catch (err) {
      if (isAuthError(err)) { setFieldState(el, "default"); return; }
      setFieldState(el, "error", { text: errorText(err, texts.error_toast_text || "") });
    }
  }

  function onFieldChange(item, el, value) {
    if ((item.type === "photo" || item.type === "file") && typeof File !== "undefined" && value instanceof File) {
      handleFileUpload(item, el, value);
      return;
    }
    closeStepConfirm();
    pending.set(item.key, toBatchValue(value));
    if (item.key === "event_type") showPresetEffect(toBatchValue(value));
    updateMainButton();
  }

  function drawStep() {
    const idx = currentStepIndex();
    const step = data.steps[Math.max(idx, 0)];
    if (!step) return;
    currentKey = step.key;
    pending.clear();
    fieldEls.clear();
    closeStepConfirm();
    body.replaceChildren();
    footerActions.classList.remove("hidden");
    backBtn.disabled = idx <= 0;
    backBtn.classList.toggle("hidden", idx <= 0);
    skipBtn.classList.toggle("hidden", step.key === "event_type");

    // Номер — с сервера (step.n / step.m): только по шагам с полями, тот же знаменатель, что у
    // прогресса «N из M готово». У подсказки (note/link) номера нет.
    if (step.n) {
      const stepOf = (texts.step_of_text || "")
        .replace("{n}", String(step.n)).replace("{m}", String(step.m));
      body.append(h("p", { class: "label-role", text: stepOf }));
    }
    body.append(h("h2", { text: step.title }));
    if (step.hint) body.append(h("p", { class: "label-role", text: step.hint }));

    if (step.key === "event_type") {
      const typeField = (step.fields || [])[0];
      if (eventTypeFieldView(step, typeField).proposed) {
        body.append(h("p", { class: "label-role", text: texts.proposed_forum_text || "" }));
      }
    }
    if (step.kind === "fields") {
      for (const item of step.fields) {
        // Поля вне выбранного города и прав менеджера доступны только для чтения.
        // Контрол не рисуем и help не сравниваем — только текст с сервера.
        if (item.editable === false) {
          body.append(h("div", { class: "field", "data-key": item.key },
            h("p", { class: "label-role", text: item.label || "" }),
            h("p", { text: item.display || "" }),
            h("p", { class: "field-help label-role", text: item.help || "" }),
          ));
          continue;
        }
        const shown = eventTypeFieldView(step, item).shown;
        const el = field(h, settingSpec(item), shown, (v) => onFieldChange(item, el, v));
        fieldEls.set(item.key, el);
        body.append(el);
      }
    } else if (step.kind === "link" && step.link) {
      body.append(h("button", {
        class: "btn ghost", type: "button", text: step.link.label || "",
        onClick: () => navigate(step.link.hash),
      }));
    }
    // kind === "note" — карточка выше уже несёт весь текст (hint), полей нет.
    consequence = h("p", { class: "label-role hidden" });
    body.append(consequence);
    fitTextareas(body);
    if (typeof requestAnimationFrame === "function") requestAnimationFrame(() => fitTextareas(body));

    updateMainButton();
  }

  function advanceFrom(savedKey) {
    const idx = data.steps.findIndex((s) => s.key === savedKey);
    const next = idx >= 0 ? data.steps[idx + 1] : data.steps[0];
    if (!data.steps.length) return;
    if (!next) { navigate("#/hub"); return; }
    currentKey = next.key;
    haptic("light");
    drawStep();
  }

  function goSkip() {
    if (busy || assignmentChanged) return;
    const idx = currentStepIndex();
    const next = data.steps[idx + 1];
    if (!data.steps.length) return;
    if (!next) { navigate("#/hub"); return; }
    currentKey = next.key;
    haptic("light");
    drawStep();
  }

  function goBack() {
    if (busy || assignmentChanged) return;
    const idx = currentStepIndex();
    if (idx <= 0) return;
    currentKey = data.steps[idx - 1].key;
    haptic("light");
    drawStep();
  }

  async function refreshData() {
    const resp = await requestSetup();
    data = resp;
    texts = data.texts || {};
    renderScope();
    renderProgress();
    renderStepList();
  }

  function showSaveError(err) {
    if (err.reason !== "assignment_changed") {
      if (!isAuthError(err)) showToast(errorText(err, texts.error_toast_text || ""));
      return;
    }
    assignmentChanged = true;
    closeStepConfirm();
    const reload = h("button", {
      class: "btn", type: "button", text: texts.assignment_reload_text,
      onClick: async () => {
        if (busy) return;
        busy = reload.disabled = true;
        try {
          await refreshData();
          assignmentChanged = false;
          pending.clear();
          clearState();
          drawStep();
        } catch (error) {
          if (!isAuthError(error)) showToast(errorText(error, texts.error_toast_text || ""));
        } finally {
          busy = reload.disabled = false;
          updateMainButton();
        }
      },
    });
    stateWrap.replaceChildren(h("div", { class: "confirm-box" },
      h("p", { role: "alert", text: texts.assignment_changed_text }), reload));
  }

  // Возвращает true при успешном сохранении (после него `data`/`texts` уже свежие).
  async function saveStep(confirmedKeys) {
    busy = true;
    updateMainButton();
    try {
      const changes = [...pending.entries()].map(([key, value]) => ({ key, value }));
      const base = {};
      const step = data.steps[currentStepIndex()];
      // Город без своей строки: local_raw = null, raw — общее значение. null в base
      // с контрактом local значит «строки не было». Нет поля local_raw — старый ответ, raw.
      for (const item of step.fields) {
        base[item.key] = Object.prototype.hasOwnProperty.call(item, "local_raw")
          ? item.local_raw
          : (item.raw ?? null);
      }
      const resp = await api("/admin/settings/batch", {
        method: "POST",
        body: { changes, base, confirm: confirmedKeys, base_contract: "local", assignment_version: data.assignment_version },
      });

      const errs = resp.errors || {};
      if (Object.keys(errs).length) {
        for (const [key, text] of Object.entries(errs)) {
          const el = fieldEls.get(key);
          if (el) setFieldState(el, "error", { text });
        }
        return false;
      }
      const needsConfirm = resp.needs_confirm || [];
      if (needsConfirm.length) {
        confirmationKeys = [...new Set([...confirmedKeys, ...needsConfirm.map((entry) => entry.key)])];
        stepConfirm.querySelector("p").textContent = needsConfirm[0].text || "";
        stepConfirm.querySelector(".btn.danger").textContent = texts.save_continue_text || texts.save_next_text || "";
        stepConfirm.querySelector(".btn.ghost").textContent = texts.cancel_save_text || "";
        stepConfirm.open();
        return false;
      }
      if ((resp.stale || []).length) {
        await refreshData();
        drawStep();
        return false;
      }
      pending.clear();
      await refreshData();
      if (resp.notice) showToast(resp.notice);
      return true;
    } catch (err) {
      showSaveError(err);
      return false;
    } finally {
      busy = false;
      updateMainButton();
    }
  }

  async function submitAndAdvance(confirmedKeys = []) {
    if (busy || assignmentChanged) return;
    const savedKey = currentKey;
    const ok = await saveStep(confirmedKeys);
    if (!ok) return;
    advanceFrom(savedKey);
  }

  async function goNext() {
    if (busy || assignmentChanged || confirmationKeys !== null) return;
    if (pending.size) {
      await submitAndAdvance();
      return;
    }
    const idx = currentStepIndex();
    const next = data.steps[idx + 1];
    if (!data.steps.length) return;
    if (!next) { navigate("#/hub"); return; }
    currentKey = next.key;
    haptic("light");
    drawStep();
  }

  async function hideTile() {
    if (busy || assignmentChanged || !data || confirmationKeys !== null) return;
    busy = true;
    updateMainButton();
    try {
      const key = "setup_wizard_dismissed";
      const resp = await api("/admin/settings/batch", {
        method: "POST",
        body: { changes: [{ key, value: "on" }], base: {}, confirm: [], assignment_version: data.assignment_version },
      });
      if (!resp.saved?.includes(key)) {
        showToast(resp.errors?.[key] || texts.error_toast_text);
        return;
      }
      if (resp.notice) showToast(resp.notice);
    } catch (err) {
      showSaveError(err);
      return;
    } finally {
      busy = false;
      updateMainButton();
    }
    navigate("#/hub");
  }

  async function loadAndRender() {
    data = null;
    renderSkeleton();
    body.replaceChildren();
    footerActions.classList.add("hidden");
    let resp;
    try {
      resp = await requestSetup();
    } catch (err) {
      clearState();
      if (isAuthError(err)) return;
      stateWrap.append(errorState(h, {
        me, text: errorText(err, texts.error_toast_text || ""), retry: loadAndRender,
      }));
      return;
    }
    data = resp;
    texts = data.texts || {};
    renderScope();
    clearState();

    title.textContent = texts.title || "";
    allStepsBtn.textContent = texts.all_steps_text || "";
    backBtn.textContent = texts.back_text || "";
    skipBtn.textContent = texts.skip_text || "";

    if (!data.steps.length) return;
    if (!currentKey || !data.steps.some((s) => s.key === currentKey)) currentKey = data.steps[0].key;

    renderProgress();
    renderStepList();
    drawStep();
  }

  await loadAndRender();
}
