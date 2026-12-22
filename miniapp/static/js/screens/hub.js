// Хаб делегата и менеджера (план 19.1-04, D-09 — делегат заперт на вариант C; D-10 — тот же
// компонент по умолчанию для менеджера, пока голосование команды не выбрало A/B/C) + одно-
// разовый привет-экран. Дом приложения при NAV_LAYOUT === "hub" (см. app.js).
//
// Делегатский состав плиток строится тем же visibleNav(), что и раскладки таб-бара.
// Дом менеджера — три режима: Работа, Настройки, Форум. Права по-прежнему проверяет сервер
// на каждом маршруте (T-19.1-14). Подсказки менеджера fail-soft (T-19.1-16).

import { visibleNav, NAV_ICONS, managerSettingsLaunchOn, applyRoleScreenTexts, publishCurrentVisit } from "../app.js";
import { coinsShopRows, coinsShopTitle } from "./coins_shop.js";
import { forumDayAccess } from "./forum_day.js";
import { icon } from "../icons.js";
import { confetti, countUp, haptic, stagger } from "../motion.js";
import {
  chromeText, fileUrl, flatRow, sectionTitle, labelText, tile, noticeBox, ambassadorLinkBlock, formatCount, screenText, errorState,
} from "../ui.js";
import { unitFor } from "../units.js";
import { personNode } from "../person.js";
import { hubStatusBody, hasBalance, orderDelegateFocus } from "../delegate_focus.js";
import { visitCard } from "../hub_visit.js";

// Phase 30 (30-05, задача 3, A2-07): плита статуса заявки. Тумблер `reg_form_status_screen`
// решает СЕРВЕР (`status.status_screen_enabled`, `miniapp/routers/hub.py::hub_status`) —
// выключен -> клиент не видит ни одного нового поля, плита остаётся сегодняшней (не кликается).
// Квик 260922-wrg (задача 2, B-2): "returning" — тот же нейтральный тон, что "pending", своей
// CSS-палитры не заводим.
const STATUS_TONE = { pending: "accent", approved: "success", rejected: "danger", returning: "accent" };

// `motion.js::haptic` не знает про `reg_form_haptics` (та управляет ТОЛЬКО модулем анкеты,
// form_types.js::haptic — свой локальный хелпер с тем же принципом) — плита статуса живёт в
// hub.js, третьей копии детекта уровня не заводим, просто гейтим вызов флагом с сервера.
function statusHaptic(status) {
  if (status && status.haptics_enabled) haptic("light");
}

// Quick 260904-aup (UAT D11 + Q4): разделение ролей — СЕРВЕР (`me.show_onboarding`, `/app/api/me`)
// решает, кому вообще положено видеть привет-экран (не сотруднику и не делегату с уже поданной
// анкетой), localStorage ниже по-прежнему решает только «показывали ли уже НА ЭТОМ устройстве».
// Раньше гейта на сервере не было — сотрудник и делегат с одобренной анкетой видели экран
// заново на новом устройстве или после очистки localStorage.
const ONBOARDING_KEY = "aiesec_miniapp_onboarding_seen_v1";

function hasSeenOnboarding() {
  try {
    return localStorage.getItem(ONBOARDING_KEY) === "1";
  } catch (_) {
    return true; // приватный режим/недоступный localStorage — не блокируем хаб повторным экраном
  }
}

function markOnboardingSeen() {
  try {
    localStorage.setItem(ONBOARDING_KEY, "1");
  } catch (_) { /* см. hasSeenOnboarding — тихо игнорируем */ }
}

function sectionLabelsFromDom() {
  try {
    return JSON.parse(document.body.dataset.sectionLabels || "{}");
  } catch (_) {
    return {};
  }
}

// Шаги «как это работает» (D-06): `miniapp_onboarding_steps` — шаги через `;`, внутри шага
// заголовок и пояснение через ` — ` (перевод строки в подписи Telegram отправляет сообщение,
// поэтому не многострочный текст). Пустые куски и лишние пробелы менеджера не рождают строк.
function parseOnboardingSteps(raw) {
  return (raw || "")
    .split(";")
    .map((s) => s.trim())
    .filter(Boolean)
    .map((s) => {
      const sepIndex = s.indexOf(" — ");
      return sepIndex === -1
        ? { title: s, meta: "" }
        : { title: s.slice(0, sepIndex), meta: s.slice(sepIndex + 3) };
    });
}

function onboardingStepRow(h, step, index) {
  return flatRow(h, {
    leadText: String(index + 1).padStart(2, "0"),
    title: step.title,
    meta: step.meta || undefined,
  });
}

// ── привет-экран (D-09): показывается один раз, все тексты из реестра — герой на плите с
// паттерном (план 23.1-03, макет mockups/02-onboarding.png) и три шага «как это работает». ──
function renderOnboarding(root, ctx, onDone) {
  const { h, me } = ctx;
  const dark = document.documentElement.dataset.theme === "dark";
  const coverId = (dark && me.cover_dark_file_id) ? me.cover_dark_file_id : me.cover_file_id;

  const plate = h("section", { class: "plate plate--onboarding" });
  if (coverId) {
    const img = h("img", { class: "onboarding-cover", src: fileUrl(coverId), alt: "" });
    img.addEventListener("error", () => img.remove()); // обложки нет/не грузится — экран всё равно корректен
    plate.append(img);
  }
  plate.append(
    h("div", { class: "onboarding-hero", text: me.onboarding_hero || "" }),
    h("div", { class: "onboarding-rule" }),
    h("p", { class: "onboarding-slogan", text: me.onboarding_text || "" }),
  );

  const steps = parseOnboardingSteps(me.onboarding_steps);
  const stepsBlock = steps.length
    ? [
      sectionTitle(h, me.onboarding_steps_title || ""),
      h("div", { class: "flat-list flush onboarding-steps" }, ...steps.map((step, i) => onboardingStepRow(h, step, i))),
    ]
    : [];

  const button = h("button", {
    class: "btn", type: "button", text: me.onboarding_cta || "",
    onClick: () => { markOnboardingSeen(); onDone(); },
  });

  root.append(plate, ...stepsBlock, button);
}

// Строка приоритетного действия (D-06): статус-или-срок — то же правило, что было у
// deadlineRow (принято / срок вышел / до {deadline_short}), это не новый литерал. Ветка
// «срок вышел» остаётся первой и не меняется (Phase 32, 32-14, D-27) — предлог «до» ставится
// только при `has_deadline`, иначе печатается готовая подпись сервера (`item.deadline_text`).
function nextActionMeta(item) {
  if (item.status === "approved") return chromeText("approved", "принято");
  if (item.overdue) return chromeText("deadline_passed", "срок вышел");
  return item.has_deadline
    ? chromeText("until_when", "до {when}", { when: item.deadline_short })
    : item.deadline_text;
}

function nextActionReward(item) {
  return item.status === "approved" && item.coins_awarded != null ? item.coins_awarded : item.coins;
}

function nextAction(h, navigate, item) {
  const reward = nextActionReward(item);
  return h("button", {
    class: "next-action", type: "button",
    onClick: () => navigate(`#/task/${item.id}`),
  },
    h("div", { class: "next-action-body" },
      h("div", { class: "next-action-title", text: item.title }),
      h("div", {
        class: "next-action-meta",
        text: [item.category_label, nextActionMeta(item)].filter(Boolean).join(" · "),
      }),
    ),
    h("div", { class: "next-action-reward" },
      h("b", { text: reward != null ? `+${reward}` : "" }),
      icon("coin"),
    ),
  );
}

// ── хаб делегата (D-09, вариант C — заперт, не часть голосования; переезд на плиту —
// план 23.1-03, макет mockups/01-hub.png) ────────────────────────────────────────────────
async function renderDelegateHub(root, ctx) {
  applyRoleScreenTexts(ctx.me, "delegate");
  const { h, api, navigate } = ctx;
  const labels = sectionLabelsFromDom();
  const items = visibleNav().filter((item) => item.delegate);

  // Плита баланса — в DOM сразу, без ожидания сети (сегодняшнее поведение): число
  // докручивается countUp'ом, надзаголовок/единица/факты дозаполняются ответом /hub.
  // Квик 260911-6i9 (пункт 1): личность делегата — предсозданный пустой слот ПЕРВЫМ узлом
  // плиты, как и остальные слоты здесь, — ответ /profile приезжает позже первого кадра,
  // DOM-порядок плиты не должен зависеть от порядка ответов Promise.allSettled ниже.
  // Квик 12.09 (UI-аудит, пункт 11): пока личность/надзаголовок/единица не дозаполнены
  // ответами ниже, слоты несут скелетон-плейсхолдер вместо пустоты — снимается одним местом
  // сразу после Promise.allSettled, независимо от того, какая ручка отказала.
  const personSlot = h("div", { class: "skeleton skeleton--person" });
  const plateEyebrow = h("div", { class: "plate-eyebrow skeleton skeleton--eyebrow", text: "" });
  const plateBig = h("div", { class: "plate-big", text: "" });
  const plateUnit = h("span", { class: "skeleton skeleton--unit", text: "" });
  const plateRow = h("div", { class: "plate-row" },
    plateBig, h("span", { class: "plate-coin" }, icon("coin")), plateUnit,
  );
  const factsSlot = h("div", {});
  const balancePlate = h("section", { class: "plate plate--hub delegate-balance" }, personSlot, plateEyebrow, plateRow, factsSlot);
  balancePlate.hidden = true;
  balancePlate.style.margin = "0 0 var(--sp-5)";
  balancePlate.style.borderRadius = "var(--radius, 12px)";

  // Phase 30 (30-05, задача 3, A2-07): короткая плита-ссылка на статус заявки — у ОДОБРЕННОГО
  // делегата сегодня нет вообще никакого сигнала «оплати до …»/«собирай монеты», кроме строки
  // в разделе «Анкета» ниже (`sectionRows["#/form"]`). Слот пуст, пока не пришёл ответ ниже —
  // тот же fail-soft приём, что у остальных слотов этой плиты (T-19.1-16).
  const statusSlot = h("div", {});
  const focusSlot = h("div", {});
  const programSlot = h("div", {});
  root.append(focusSlot);

  // Приоритетное действие — заполняется только когда известны и текст надзаголовка (/hub),
  // и само задание (/tasks); до тех пор слот пуст, никакой пустой рамки не рисуется.
  const nextSlot = h("div", {});
  focusSlot.append(statusSlot, nextSlot, programSlot);

  // Разделы — строятся сразу из visibleNav() (право по-прежнему проверяет сервер на каждом
  // маршруте, T-19.1-14); надзаголовок и значения справа дозаполняются ответами ниже
  // (fail-soft, T-19.1-16: не ответившая ручка даёт строку без значения, не пустой экран).
  const sectionsEyebrow = h("div", { class: "section-title", text: "" });
  const sectionsList = h("div", { class: "flat-list flush" });
  const sectionRows = {};
  for (const item of items) {
    const rowEl = flatRow(h, {
      icon: NAV_ICONS[item.hash],
      // D-04 (план 23.1-07): строка уже несёт Lucide-иконку слева — ведущий эмодзи подписи
      // реестра (labelText, ui.js) здесь не дублируется рядом с ней.
      title: labelText(item.label || labels[item.section] || item.section),
      value: item.hash === "#/form" ? (ctx.me.form_status_label || "") : "",
      valueCls: item.hash === "#/form" && ctx.me.form_status === "approved" ? "ok" : undefined,
      chevron: true,
      onClick: () => navigate(item.hash),
    });
    sectionRows[item.hash] = rowEl;
    sectionsList.append(rowEl);
  }
  root.append(sectionsEyebrow, sectionsList, balancePlate);

  // Приёмка 17.09 (п.1): постоянное место реф-ссылки — заполняется ниже, только если сервер
  // прислал `hub.referral` (то же правило видимости, что у кнопки чата «🔗 Моя реферальная
  // ссылка»: тумблер `menu_referral` + одобренная заявка). Пусто, пока ответ /hub не пришёл —
  // тот же fail-soft приём, что у остальных слотов этой плиты (T-19.1-16).
  const referralSlot = h("div", {});
  root.append(referralSlot);

  const anchorSlot = h("div", {});
  root.append(anchorSlot);

  const setSectionValue = (hash, value, cls) => {
    const valueEl = sectionRows[hash]?.querySelector(".flat-row-value");
    if (!valueEl) return;
    valueEl.textContent = value;
    if (cls) valueEl.classList.add(cls);
  };

  // Счётчики плиты и строк — фоновые: раздел, выключенный чекбоксом, отвечает 403 section_off,
  // и без quiet ядро увело бы всю главную в «Нет доступа». Выключенный раздел не зовём вовсе.
  // /hub — без quiet: его 403 delegate_gate (прошлый сезон) обязан показать свой экран.
  const sec = (name) => Boolean(ctx.me.sections && ctx.me.sections[name]);
  const skip = Promise.reject(new Error("section_off"));
  skip.catch(() => {});
  const [balanceR, historyR, profileR, tasksR, hubR, statusR] = await Promise.allSettled([
    sec("coins") ? api("/coins/balance", { quiet: true }) : skip,
    sec("coins") ? api("/coins/history?offset=0&limit=1", { quiet: true }) : skip,
    sec("profile") ? api("/profile", { quiet: true }) : skip,
    sec("tasks") ? api("/tasks?offset=0&limit=2", { quiet: true }) : skip,
    api("/hub"),
    ctx.me.form_access ? api("/hub/status", { quiet: true }) : skip,
  ]);

  // Снять скелетон одним местом, до разбора результатов: отказ любой ручки не должен
  // оставить вечный плейсхолдер вместо пустой строки.
  personSlot.classList.remove("skeleton", "skeleton--person");
  plateEyebrow.classList.remove("skeleton", "skeleton--eyebrow");
  plateUnit.classList.remove("skeleton", "skeleton--unit");

  if (balanceR.status === "fulfilled") {
    const bal = balanceR.value;
    balancePlate.hidden = !hasBalance(bal);
    if (!balancePlate.hidden) countUp(plateBig, 0, bal.balance);
    if (bal && bal.rank != null) {
      plateRow.append(h("span", {
        class: "chip sec",
        text: bal.participants
          ? chromeText("rank_of", "{rank}-й из {total}", { rank: bal.rank, total: bal.participants })
          : chromeText("rank_ord", "{rank}-й", { rank: bal.rank }),
      }));
    }
    setSectionValue("#/leaderboard", bal?.rank == null
      ? chromeText("no_place", "пока без места")
      : chromeText("you_rank_low", "ты {rank}-й", { rank: bal.rank }));
  }
  if (historyR.status === "fulfilled" && historyR.value) {
    setSectionValue("#/coins", opsCount(historyR.value.total));
  }
  if (profileR.status === "fulfilled" && profileR.value) {
    const p = profileR.value;
    // Квик 260911-6i9 (пункт 1): личность плиты из уже выполняемого запроса /profile —
    // второго запроса к серверу не заводим. Отказ ручки (ветка "rejected" выше по allSettled)
    // оставляет слот пустым — плита остаётся рабочей, просто без имени.
    personSlot.append(personNode(h, {
      avatarUrl: p.avatar_url, initials: p.initials, name: p.display_name,
    }, { compact: true }));
    if (p.payment_status_label) {
      // D-08: пусто = модуль оплаты выключен — строка «Профиль» остаётся без значения.
      setSectionValue("#/profile", p.payment_status_label);
    }
  }
  if (tasksR.status === "fulfilled" && tasksR.value) {
    setSectionValue("#/tasks", chromeText("active_n", "{n} активных", { n: tasksR.value.total }));
  }

  // Phase 30 (30-05, задача 3): плита видна, только пока есть активная заявка (сервер прислал
  // `tile_text`) И включён `reg_form_status_screen` (`status_screen_enabled`) — выключенный
  // тумблер оставляет слот пустым, делегат не видит ничего нового (сегодняшнее поведение).
  if (statusR.status === "fulfilled") {
    const status = statusR.value;
    if (status?.status_screen_enabled && (status.badge || status.title)) {
      setSectionValue("#/form", status.badge || status.title);
    }
    // Квик 260922-wrg (задача 2, B-2): "returning" не несёт status_screen_enabled (сервер его
    // всегда шлёт false — у возвращенца нет расширенного экрана статуса), но плита всё равно
    // положена — тап ведёт прямо на #/form, а не на #/status.
    const isReturning = status && status.status === "returning";
    const statusText = status?.tile_text || status?.badge || status?.title || status?.heading;
    if (status && statusText && (status.status_screen_enabled || (isReturning && sectionRows["#/form"]))) {
      const tone = STATUS_TONE[status.status] || "accent";
      const openStatus = () => { statusHaptic(status); navigate(isReturning ? "#/form" : "#/status"); };
      statusSlot.append(h("button", {
        class: `next-action status-tile status-${tone}`, type: "button",
        "aria-label": statusText, onClick: openStatus,
      },
        icon(status.status === "approved" ? "check" : status.status === "rejected" ? "alert-triangle"
          : isReturning ? "refresh-cw" : "clock-4"),
        h("div", { class: "next-action-body" }, h("div", { class: "next-action-title", text: statusText })),
        h("span", { class: "flat-row-chev" }, icon("chevron-right")),
      ));
    } else if (status?.heading) {
      statusSlot.append(h("div", { class: "card" },
        h("div", { class: "title", text: status.heading }),
        status.body ? h("p", { text: status.body }) : null));
    }
  } else if (ctx.me.form_access) {
    statusSlot.append(errorState(h, { me: ctx.me, text: screenText("load_error"), retry: () => {
      root.replaceChildren();
      renderHub(root, ctx);
    } }));
  }

  const program = items.find((item) => item.hash === "#/program");
  const statusData = statusR.status === "fulfilled" ? statusR.value : null;
  const paymentStatus = profileR.status === "fulfilled" ? profileR.value?.payment_status : null;
  if (program && statusData?.status === "approved" && paymentStatus === "paid") {
    const title = labelText(program.label || labels[program.section] || program.section);
    programSlot.append(h("button", {
      class: "next-action status-tile", type: "button", onClick: () => navigate(program.hash),
    }, icon(NAV_ICONS[program.hash]), h("div", { class: "next-action-body" },
      h("div", { class: "next-action-title", text: title })),
    h("span", { class: "flat-row-chev" }, icon("chevron-right"))));
  }
  orderDelegateFocus(focusSlot, { status: statusSlot, task: nextSlot, program: programSlot }, {
    isDelegate: ctx.me.is_delegate, status: statusData?.status, paymentStatus,
    hashes: items.map((item) => item.hash),
  });

  if (hubR.status === "fulfilled" && hubR.value) {
    const hub = hubR.value;
    plateEyebrow.textContent = hub.balance_eyebrow || "";
    // Число на плите — баланс: «1 балл», «22 балла» (без баланса — подпись как есть).
    const shown = balanceR.status === "fulfilled" ? (balanceR.value?.balance || 0) : null;
    plateUnit.textContent = shown == null ? (hub.balance_unit || "") : unitFor(shown, hub.balance_unit);
    // Идея №4 бэклога чек-ина: «✅ Ты отмечен» — та же плита фактов, что tasks_fact/days_fact,
    // третьей строкой (сервер уже решил видимость: `checkin_qr_enabled` + отметка есть,
    // `miniapp/routers/hub.py::_checkin_status_fact`).
    if (hub.tasks_fact || hub.days_fact || hub.checkin_status_fact) {
      factsSlot.append(
        h("hr", { class: "plate-rule" }),
        h("div", { class: "plate-facts" },
          hub.tasks_fact ? h("span", { text: hub.tasks_fact }) : null,
          hub.days_fact ? h("span", { text: hub.days_fact }) : null,
          hub.checkin_status_fact ? h("span", { text: hub.checkin_status_fact }) : null,
        ),
      );
    }
    sectionsEyebrow.textContent = hub.sections_eyebrow || "";
    // Приёмка 17.09 (п.1): постоянное место реф-ссылки — та же плита-компонент, что финальный
    // экран анкеты (`ui.js::ambassadorLinkBlock`), второй копии рендера нет. `hub.referral` —
    // `null`, когда тумблер `menu_referral` выключен для города делегата (кнопки в чате тоже
    // нет), поэтому слот тогда остаётся пустым.
    if (hub.referral) {
      const { el: referralNotice, say: sayReferral } = noticeBox(h);
      referralSlot.append(
        sectionTitle(h, hub.referral.label || ""),
        ambassadorLinkBlock(h, hub.referral, { haptic, say: sayReferral }),
        referralNotice,
      );
    }
    if (hub.visit_action) {
      nextSlot.append(visitCard(h, ctx.tg, hub.visit_action));
    } else if (tasksR.status === "fulfilled" && tasksR.value?.items?.length) {
      nextSlot.append(
        sectionTitle(h, hub.next_eyebrow || ""),
        nextAction(h, navigate, tasksR.value.items[0]),
      );
    }
    if (hub.event_dates || hub.event_place) {
      anchorSlot.append(h("div", { class: "screen-anchor" },
        icon("calendar"),
        h("div", {},
          hub.event_dates ? h("div", { class: "screen-anchor-title", text: hub.event_dates }) : null,
          hub.event_place ? h("div", { class: "screen-anchor-sub", text: hub.event_place }) : null,
        ),
      ));
    }
  }
}

// ── хаб из одних плиток: не-делегат с доступной анкетой (D-24, gap closure фазы 21) ────
// Незарегистрированный/pending/rejected видит плитку «Анкета» (form_access), но остальные
// делегатские ручки (/coins|/profile|/tasks) отвечают ему 403 — герой и «Ближайший
// дедлайн» не рисуются, запросов к ним нет. Подпись плитки анкеты — статус с сервера.
async function renderTilesOnlyHub(root, ctx, items) {
  const { h, api, navigate } = ctx;
  const labels = sectionLabelsFromDom();

  // Плита «Анкета на проверке / заявка отклонена» (UAT D3): запрашивается только когда
  // статус вообще может нести текст — approved/none/draft получают heading: None и ручку
  // можно не звать вовсе. Отказ ручки -> плиты нет, плитки на месте (fail-soft, T-19.1-16).
  if (
    ctx.me.form_status === "pending" || ctx.me.form_status === "rejected"
    || ctx.me.form_status === "approved" || ctx.me.form_status === "returning" || ctx.me.form_status === "waitlist"
  ) {
    try {
      const status = await api("/hub/status", { quiet: true });
      // Одобренная заявка несёт текст ТОЛЬКО в новых полях (`tile_text`/`title`) — `heading`/
      // `body` у неё пустые и до этого плана (approved никогда не показывал строку статуса).
      if (status && (status.heading || status.tile_text)) {
        const plate = h("section", { class: "plate plate--hub" },
          h("h1", { text: (status.status_screen_enabled ? status.badge || status.title : status.heading) || status.tile_text || "" }),
          h("hr", { class: "plate-rule" }),
          h("p", { class: "plate-sub", text: hubStatusBody(status) }),
          // Quick 260904-liz: строка причины отказа — второй узел, создаётся ТОЛЬКО когда
          // сервер прислал reason_line (нет причины/старый отказ -> None -> узла нет вовсе,
          // «Причина: None» на экране невозможна). Подстановка уже сделана на сервере
          // (miniapp/routers/hub.py) — здесь только textContent, никакого форматирования.
          status.reason_line ? h("p", { class: "plate-sub", text: status.reason_line }) : null,
        );
        // Phase 30 (30-05, задача 3): тумблер выключен -> ниже как раньше (инлайн-кнопка
        // «Поправить»/«Изменить», карточка НЕ кликается) — сегодняшнее поведение без единого
        // изменения. Тумблер включён -> вся карточка становится ссылкой на #/status (там уже
        // есть та же кнопка-действие), второй, дублирующей кнопки внутри плиты не остаётся.
        if (status.status_screen_enabled) {
          plate.classList.add(`status-${STATUS_TONE[status.status] || "accent"}`, "clickable");
          plate.setAttribute("role", "button");
          plate.setAttribute("tabindex", "0");
          plate.setAttribute("aria-label", status.tile_text || status.heading || "");
          const openStatus = () => { statusHaptic(status); navigate("#/status"); };
          plate.addEventListener("click", openStatus);
          plate.addEventListener("keydown", (e) => {
            if (e.key === "Enter" || e.key === " ") { e.preventDefault(); openStatus(); }
          });
          plate.append(h("span", { class: "flat-row-chev" }, icon("chevron-right")));
        } else if ((status.status === "rejected" || status.status === "returning") && status.cta_text) {
          // Квик 260922-wrg (задача 2, B-2/A-5): тот же приём, что у rejected без расширенного
          // экрана — кнопка ведёт прямо на #/form (у rejected при deny cta_text уже None,
          // сервер убрал кнопку сам, см. hub_status).
          plate.append(h("button", {
            class: "btn", type: "button", text: status.cta_text,
            onClick: () => navigate("#/form"),
          }));
        }
        root.append(plate);
        if (status.event_dates || status.event_place) {
          root.append(h("div", { class: "screen-anchor" },
            icon("calendar"),
            h("div", {},
              status.event_dates ? h("div", { class: "screen-anchor-title", text: status.event_dates }) : null,
              status.event_place ? h("div", { class: "screen-anchor-sub", text: status.event_place }) : null,
            ),
          ));
        }
      }
    } catch (_) {
      // fail-soft (T-19.1-16): плиты нет, плитки всё равно рисуются ниже
    }
  }

  const tiles = h("div", { class: "tiles" });
  for (const item of items) {
    tiles.append(tile(h, {
      onClick: () => navigate(item.hash),
      iconName: NAV_ICONS[item.hash],
      // D-04: плитка уже несёт Lucide-иконку слева — ведущий эмодзи подписи реестра здесь
      // не дублируется рядом с ней (тот же приём, что renderDelegateHub чуть выше).
      label: labelText(item.label || labels[item.section] || item.section),
      meta: item.hash === "#/form" ? (ctx.me.form_status_label || "") : "",
    }));
  }
  stagger(tiles); // квик 260915-4mw (ANIM-05): плитки хаба появляются лесенкой ≤8 подряд
  root.append(tiles);
}

// ── хаб менеджера: три режима (Работа, Настройки, Форум), не группы разделов ─────────────

// Плитка «📊 Дашборд» (quick 260903): открывает веб-дашборд во внешнем браузере — НЕ раздел
// NAV (нет hash/секции), поэтому не строится через tile()/visibleNav(). Адрес и подпись
// приходят с сервера (`/app/api/me` -> dashboard_url/dashboard_tile_label): адрес — деплойный
// `cfg.public_url` (D-05/D-19, тот же источник, что у кнопки «🌐 Открыть дашборд» в боте),
// пустой -> плитки нет вовсе. Тот же приём, что у остальных плиток группы «data» — в
// Telegram-клиенте открываем через WebApp SDK (tg.openLink), вне Telegram — обычной вкладкой.
function openDashboardLink(tg, url) {
  if (tg && typeof tg.openLink === "function") tg.openLink(url);
  else window.open(url, "_blank", "noopener");
}

function dashboardTile(h, tg, me) {
  if (!me.dashboard_url) return null;
  return h("button", {
    type: "button",
    class: "tile",
    onClick: () => openDashboardLink(tg, me.dashboard_url),
  },
    icon("link"),
    h("b", { text: me.dashboard_tile_label || "" }),
  );
}

// Счётчик истории баллов склоняется по числу: шаблон из реестра
// (miniapp_coins_ops_count_text) через formatCount, как у остальных счётчиков; без шаблона — число.
function opsCount(n) {
  return formatCount(screenText("coins_ops_count") || "{n}", Number(n) || 0);
}

const MANAGER_MODE_KEY = "aiesec_miniapp_manager_mode_v1";

function storedManagerMode() {
  try {
    const value = localStorage.getItem(MANAGER_MODE_KEY);
    if (value === "work" || value === "settings" || value === "forum") return value;
  } catch (_) { /* приватный режим — как пустой ключ */ }
  return "work";
}

function setManagerMode(mode) {
  try { localStorage.setItem(MANAGER_MODE_KEY, mode); }
  catch (_) { /* приватный режим */ }
}

// Пин на запуск: query выбирает режим один раз и не пишет ключ. Явный тап сегмента — пишет.
let managerModePin = null;

function currentManagerMode() {
  if (managerModePin == null) {
    managerModePin = managerSettingsLaunchOn() ? "settings" : storedManagerMode();
  }
  return managerModePin;
}

function pickManagerMode(mode) {
  if (mode === currentManagerMode()) return;
  managerModePin = mode;
  setManagerMode(mode);
}

let managerViewPin = null;

function managerViewForced() {
  if (managerViewPin == null) managerViewPin = managerSettingsLaunchOn();
  return managerViewPin === true;
}

function dismissManagerViewForce() {
  managerViewPin = false;
}

let seasonRecapCelebrated = false;

// Право плитки — в одном месте. Цикла счётчиков нет: чужая ручка рисовала «Нет доступа».
function managerFetcherFor(me, fetcher) {
  return Array.isArray(me && me.caps) && me.caps.includes(fetcher.cap);
}

async function renderManagerHub(root, ctx, opts = {}) {
  applyRoleScreenTexts(ctx.me, "manager");
  // opts оставлен: ветка анкеты и переключатель роли по-прежнему передают skipHero.
  void opts;
  const { h, api, navigate, me } = ctx;
  if (me.workspace) {
    const { render } = await import("./workspace.js");
    const panel = h("div");
    root.append(panel);
    return render(panel, { topic: "home" }, ctx);
  }
  const hasCap = (cap) => managerFetcherFor(me, { cap });

  // Квик 260915-4mu: плитка мастера первой настройки — первым блоком экрана, ПЕРЕД
  // подсказками ниже. Решение «показывать/нет» и текст прогресса считает сервер
  // (`show_tile`/`texts`, `GET /admin/setup`), хаб только рисует. Fail-soft — тот же приём,
  // что у `/admin/settings/hints` (403 у делегата без права `settings` даёт хаб без плитки,
  // не падение экрана).
  // Без права «settings» (волонтёр входа, модератор) оба запроса ниже не делаем вовсе: сервер
  // ответил бы 403, а ядро нарисовало бы «Нет доступа» поверх главной. quiet — страховка на
  // случай выключенного раздела настроек: тот же 403, но экран не трогаем.
  const canSettings = Array.isArray(me && me.caps) && me.caps.includes("settings");
  let setup = null;
  try {
    setup = canSettings ? await api("/admin/setup", { quiet: true }) : null;
  } catch (_) {
    setup = null;
  }
  if (setup && setup.show_tile) {
    const setupTiles = h("div", { class: "tiles" });
    setupTiles.append(tile(h, {
      onClick: () => navigate("#/setup"),
      iconName: "sparkles",
      label: labelText(setup.texts.tile_label),
      meta: (setup.texts.progress_note_text || "")
        .replace("{done}", String(setup.done_count)).replace("{total}", String(setup.total)),
    }));
    root.append(setupTiles);
  }

  // Подсказка про незаданную «🗓 Дата отсчёта до форума» (quick 260903, D-06): текст и решение
  // «показывать/нет» считает сервер — hub.js только рисует. Отказ ручки даёт хаб без строки,
  // а не падение экрана. Строка про настройку, не про очередь.
  // Пока ответ не пришёл — скелетон, не «…». И при ошибке, и после ответа скелетон снимается.
  const hintsMeta = h("div", { class: "skeleton skeleton--meta", text: "" });
  if (canSettings) root.append(hintsMeta);
  let countdown = null;
  let quietQueue = null;
  try {
    const hints = canSettings ? await api("/admin/settings/hints", { quiet: true }) : null;
    countdown = hints && hints.countdown ? hints.countdown : null;
    // Quick 260904-dq1: «в очереди: N» — тот же fail-soft приём, что countdown выше; текст
    // считает сервер, hub.js только рисует строку, когда она непустая.
    quietQueue = hints && hints.quiet_queue ? hints.quiet_queue : null;
    hintsMeta.textContent = "";
    hintsMeta.classList.remove("skeleton", "skeleton--meta");
    hintsMeta.remove();
  } catch (_) {
    hintsMeta.textContent = "";
    hintsMeta.classList.remove("skeleton", "skeleton--meta");
    hintsMeta.remove();
    countdown = null;
    quietQueue = null;
  }
  if (countdown) {
    root.append(h("div", { class: "flat-list" },
      flatRow(h, {
        icon: "calendar",
        title: countdown.text,
        chevron: true,
        onClick: () => navigate(countdown.hash),
      }),
    ));
  }
  if (quietQueue) {
    root.append(h("div", { class: "flat-list" },
      flatRow(h, {
        icon: "clock",
        title: quietQueue.text,
        chevron: true,
        onClick: () => navigate(quietQueue.hash),
      }),
    ));
  }

  // Карточка сезона — между подсказками и сегментом. Список режимов её не ждёт.
  // Пустая точка без класса карточки стоит сразу. Ответ с show === true ставит карточку
  // на её место; отказ, ошибка и show !== true карточку не создают. Скрытие — только
  // после ok === true. Новый рендер отсоединяет точку, и старый then ничего не дописывает.
  if (hasCap("stats")) {
    const slot = h("div");
    root.append(slot);
    const dismissSeasonRecap = (card) => api("/stats/season-recap/dismiss", {
      method: "POST",
      quiet: true,
    }).then((res) => {
      if (res && res.ok === true) card.remove();
    }).catch(() => {});
    api("/stats/season-recap", { quiet: true }).then((data) => {
      if (!slot.isConnected) return;
      if (!data || data.show !== true) return;
      const card = h("div", { class: "card" });
      const grid = h("div", { class: "stats" });
      grid.style.gap = "var(--sp-4)";
      const asFigure = (value) => (value == null ? "…" : String(value));
      const figureFor = (label, value, note) => {
        grid.append(h("div", {},
          h("div", { class: "home-figure", text: asFigure(value) }),
          h("div", { class: "label-role", text: label }),
          note ? h("div", { class: "label-role", text: note }) : null,
        ));
      };
      figureFor("Заявки", data.applications);
      figureFor("Пришедшие", data.arrived);
      figureFor("Игроки", data.participants, "по всем городам");
      figureFor("Вопросы", data.questions);
      const hide = h("button", {
        type: "button",
        class: "muted",
        text: "Скрыть итог",
        onClick: () => dismissSeasonRecap(card),
      });
      hide.style.marginTop = "var(--sp-4)";
      hide.style.background = "transparent";
      hide.style.border = "0";
      hide.style.padding = "0";
      hide.style.minHeight = "var(--tap-min)";
      hide.style.font = "inherit";
      hide.style.cursor = "pointer";
      card.append(h("h1", { text: "Сезон прошёл" }), grid, hide);
      slot.replaceWith(card);
      if (!seasonRecapCelebrated) {
        seasonRecapCelebrated = true;
        confetti(card);
      }
    }).catch(() => {});
  }

  const conference = me.event_type === "conference";
  const day = forumDayAccess(me);
  const forumDayVisible = Object.values(day).some(Boolean);
  const workRows = [
    { cap: "moderate_reg", icon: "clipboard-list", title: "Отбор заявок", hash: "#/applications" },
    { cap: "checkin", icon: "camera", title: "Сканер QR", hash: "#/scanner" },
    {
      cap: null, icon: "calendar", title: "Расписание", hash: "#/program",
      meta: "Посмотреть программу участника",
    },
    { cap: "settings", icon: "pen-line", title: "Как изменить программу", hash: "#/chat/program" },
    { folder: "forum-day", icon: "map-pin", title: conference ? "День конференции" : "День форума", hash: "#/forum-day" },
    { cap: "moderate_reg", icon: "file-text", title: "Разметить сертификат", hash: "#/certificate-markup" },
    { cap: "moderate_reg", icon: "help-circle", title: "Вопросы делегатов", hash: "#/questions" },
    { cap: "broadcast", icon: "mail", title: "Рассылка", hash: "#/chat/broadcast" },
    ...(coinsShopRows(me).length
      ? [{ cap: null, icon: "coins", title: coinsShopTitle(me), hash: "#/coins-shop" }]
      : []),
    { cap: "stats", icon: "bar-chart-2", title: "Цифры", hash: "#/figures" },
    { cap: "moderate_amb", icon: "user", title: "Амбассадоры", hash: "#/chat/amb" },
  ];
  const settingsRows = [
    { cap: "settings", icon: "settings", title: "Первая настройка", hash: "#/setup" },
    { cap: "settings", icon: "smartphone", title: "Кнопки меню делегата", hash: "#/settings/row-menu" },
    { cap: "settings", icon: "pen-line", title: "Тексты делегату", hash: "#/settings/row-texts" },
    { cap: "settings", icon: "pencil", title: "Вопросы анкеты", hash: "#/settings/row-questions" },
    { cap: "settings", icon: "ban", title: "Правила автоотказа", hash: "#/admin-reject-rules" },
    { cap: "settings", icon: "file-text", title: "Таблица и формы", hash: "#/sheets-forms" },
    { cap: "settings", icon: "clock", title: "Запись и напоминания", hash: "#/settings/row-reminders" },
    { cap: "settings", icon: "wallet", title: "Оплата и согласия", hash: "#/settings/row-pay" },
    { cap: "settings", icon: "message-circle", title: "Чат города", hash: "#/settings/row-chat" },
    { cap: "settings", alsoCap: "moderate_amb", icon: "user", title: "Амбассадоры", hash: "#/settings/row-amb" },
    { cap: "settings", icon: "settings", title: "Редкое", hash: "#/settings/row-rare" },
    { cap: "settings", icon: "image", title: "Рамки на макете QR", hash: "#/qr-card-layout" },
  ];
  const forumTiles = [
    { cap: "checkin", icon: "camera", title: "Сканер QR", hash: "#/scanner", meta: "Отметка на входе" },
    { cap: null, icon: "calendar", title: "Расписание", hash: "#/program", meta: "Посмотреть сессии" },
    { cap: "settings", icon: "pen-line", title: "Как изменить программу", hash: "#/chat/program" },
    { cap: "checkin", icon: "check-circle-2", title: "Отметки", hash: "#/arrivals", meta: "Кто на площадке" },
    { cap: "moderate_reg", icon: "alert-triangle", title: "SOS", hash: "#/chat/sos", meta: "Пока в чате" },
    { cap: "checkin", icon: "briefcase", title: "Находки", hash: "#/chat/lost", meta: "Пока в чате" },
    { shopPoint: true, icon: "wallet", title: "Магазин", hash: "#/scanner/shop", meta: "Стойка выдачи" },
    { cap: "moderate_game", icon: "coins", title: "Баллы", hash: "#/admin-coins" },
  ];
  const visible = (item) => {
    if (item.folder === "forum-day") return forumDayVisible;
    if (item.hash === "#/program") return day.canSeeProgram;
    if (item.hash === "#/scanner" || item.hash === "#/arrivals") return day.canScan;
    if (item.hash === "#/chat/program") return day.canEditProgram;
    if (item.hash === "#/admin-coins") return coinsShopRows(me).some((row) => row.hash === item.hash);
    if (item.hash === "#/applications" && !me.sections?.applications) return false;
    if (item.hash === "#/questions" && !me.sections?.questions) return false;
    if (item.hash === "#/figures" && !me.sections?.stats) return false;
    if (item.cap === "settings" && !me.sections?.settings) return false;
    if (item.shopPoint) return me != null && me.shop_point_available === true;
    if (item.alsoCap && !hasCap(item.alsoCap)) return false;
    if (!item.cap) return true;
    return hasCap(item.cap);
  };
  // Вкладка только если в режиме есть строка этой роли. Запомненный режим без строк
  // не оставляем: он открывал пустой экран. Ключ не пишем.
  const modeCatalog = [
    { id: "work", label: "Работа", rows: workRows },
    { id: "settings", label: "Настройки", rows: settingsRows },
    { id: "forum", label: conference ? "Конференция" : "Форум", rows: forumTiles },
  ];
  const openModes = modeCatalog.filter((entry) => entry.rows.some(visible));
  const requested = currentManagerMode();
  const mode = openModes.some((entry) => entry.id === requested)
    ? requested
    : (openModes[0] ? openModes[0].id : requested);
  const seg = (id, label) => h("button", {
    class: `hub-seg-btn${mode === id ? " active" : ""}`,
    type: "button",
    role: "tab",
    "aria-selected": mode === id ? "true" : "false",
    text: label,
    onClick: () => {
      if (mode === id) return;
      pickManagerMode(id);
      root.replaceChildren();
      renderHub(root, ctx);
    },
  });
  if (openModes.length) {
    root.append(h("div", {
      class: conference ? "hub-seg hub-seg-conference" : "hub-seg",
      role: "tablist",
      "aria-label": "Режим менеджера",
    }, ...openModes.map((entry) => seg(entry.id, entry.label))));
  }

  const picked = openModes.find((entry) => entry.id === mode);
  const source = picked ? picked.rows : [];
  const items = source.filter(visible);
  if (!items.length) {
    root.append(
      h("h1", { text: "В этом режиме пусто" }),
      h("p", { text: "Для вашей роли здесь нет строк. Если дело пропало, попросите того, кто выдаёт доступ, проверить права." }),
    );
    return;
  }
  if (mode === "forum") {
    const tiles = h("div", { class: "tiles" });
    for (const item of items) {
      tiles.append(tile(h, {
        onClick: () => navigate(item.hash),
        iconName: item.icon,
        label: item.title,
        meta: item.meta || "",
      }));
    }
    stagger(tiles);
    root.append(tiles);
    return;
  }
  root.append(h("div", { class: "flat-list" }, items.map((item) => flatRow(h, {
    icon: item.icon,
    title: item.title,
    meta: item.meta,
    chevron: true,
    onClick: () => navigate(item.hash),
  }))));
}

// Выбор вида хаба для делегата-менеджера (владелец 02.09: «неудобно, когда всё на одном
// экране») — сегмент-переключатель сверху, выбор живёт в localStorage этого устройства.
const HUB_MODE_KEY = "aiesec_miniapp_hub_mode_v1";

function hubMode() {
  try { return localStorage.getItem(HUB_MODE_KEY) === "manager" ? "manager" : "delegate"; }
  catch (_) { return "delegate"; }
}

function setHubMode(mode) {
  try { localStorage.setItem(HUB_MODE_KEY, mode); } catch (_) { /* приватный режим */ }
}

function markHubRole(root, role) {
  if (root && root.dataset) root.dataset.hubRole = role;
}

function modeSwitch(h, active, onPick) {
  const seg = (mode, label) => h("button", {
    class: `hub-seg-btn${active === mode ? " active" : ""}`,
    type: "button", text: label,
    onClick: () => { if (active !== mode) onPick(mode); },
  });
  return h("div", { class: "hub-seg", role: "tablist" },
    seg("delegate", chromeText("role_delegate", "Делегат")), seg("manager", chromeText("role_manager", "Менеджер")));
}

async function renderHub(root, ctx) {
  // Менеджер, прошедший регистрацию делегатом (наш обычный случай), получает ОБА вида:
  // переключатель «Делегат | Менеджер» сверху (владелец 02.09), менеджерский вид — та же
  // карта разделов, что корень /admin (ADMIN-IA-04). До 02.09 is_delegate прятал менеджерскую
  // часть целиком — «Проверка сдач»/«Статистика» были недостижимы (находка приёмки 19-10).
  // У чистого делегата и чистого менеджера переключателя нет — рисуется единственный вид.
  const isDelegate = Boolean(ctx.me.is_delegate);
  // «Амбассадоры» в режиме «Работа» не стоят в NAV, поэтому visibleNav() их не видит.
  // Капа читается на каждом рендере: отзыв moderate_amb убирает менеджерский вход.
  const caps = Array.isArray(ctx.me && ctx.me.caps) ? ctx.me.caps : [];
  const hasManager = ctx.me.workspace || visibleNav().some((item) => !item.delegate)
    || caps.includes("moderate_amb") || coinsShopRows(ctx.me).length > 0;
  const delegateItems = visibleNav().filter((item) => item.delegate);
  const forceManager = managerViewForced();
  // Не-делегат с доступной анкетой (D-24): плитка анкеты над менеджерскими разделами (если
  // они есть) — незарегистрированный менеджер не теряет ни того, ни другого.
  if (!isDelegate && delegateItems.length) {
    await renderTilesOnlyHub(root, ctx, delegateItems);
    if (hasManager || forceManager) {
      await renderManagerHub(root, ctx, { skipHero: true });
      markHubRole(root, "manager");
    } else {
      markHubRole(root, "delegate");
    }
    return;
  }
  if (isDelegate && (hasManager || forceManager)) {
    const mode = forceManager ? "manager" : hubMode();
    if (hasManager) {
      root.append(modeSwitch(ctx.h, mode, (next) => {
        dismissManagerViewForce();
        setHubMode(next);
        root.replaceChildren();
        renderHub(root, ctx).then(() => publishCurrentVisit(), () => {});
      }));
    }
    if (mode === "manager") {
      await renderManagerHub(root, ctx, { skipHero: false });
      markHubRole(root, "manager");
    } else {
      await renderDelegateHub(root, ctx);
      markHubRole(root, "delegate");
    }
  } else if (isDelegate) {
    await renderDelegateHub(root, ctx);
    markHubRole(root, "delegate");
  } else {
    await renderManagerHub(root, ctx);
    markHubRole(root, "manager");
  }
}

export async function render(root, params, ctx) {
  const { setMainButton } = ctx;
  setMainButton(null); // хаб — дом; MainButton здесь не показывается (D-10 вариант C)

  if (ctx.me.show_onboarding && !hasSeenOnboarding()) {
    renderOnboarding(root, ctx, () => {
      root.replaceChildren();
      renderHub(root, ctx);
    });
    return;
  }
  await renderHub(root, ctx);
}
