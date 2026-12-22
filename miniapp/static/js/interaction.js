// Решение, что отправить после видимого экрана. Без URL, cookie и initData.

export const IDLE_MS = 30 * 60 * 1000;

const SCREENS = {
  hub: "hub",
  program: "program",
  tasks: "tasks",
  shop: "shop",
  profile: "profile",
  form: "form",
  faq: "faq",
  contacts: "contacts",
  coins: "coins",
  settings: "settings",
  applications: "applications",
  review: "review",
  scanner: "checkin",
  "admin-tasks": "admin_tasks",
};

const CONTROLS = {
  hub: "nav_hub",
  program: "nav_program",
  tasks: "nav_tasks",
  shop: "nav_shop",
  profile: "nav_profile",
  form: "nav_form",
  faq: "nav_faq",
  contacts: "nav_contacts",
  coins: "nav_coins",
  settings: "nav_settings",
  applications: "nav_applications",
  review: "nav_review",
  "admin-tasks": "nav_admin_tasks",
  scanner: "nav_scanner",
};

// Кнопка знает свой экран. Текущий hash сюда не подставляется.
const BUTTON_SCREEN = {
  nav_hub: "hub",
  nav_program: "program",
  open_program: "program",
  nav_tasks: "tasks",
  nav_shop: "shop",
  nav_profile: "profile",
  nav_form: "form",
  nav_faq: "faq",
  nav_contacts: "contacts",
  nav_coins: "coins",
  nav_settings: "settings",
  save_setting: "settings",
  nav_applications: "applications",
  nav_review: "review",
  nav_admin_tasks: "admin_tasks",
  nav_scanner: "checkin",
  submit_task: "submissions",
};

function routeName(hash) {
  return String(hash || "").replace(/^#\//, "").split(/[/?&#]/)[0];
}

const ORGANIZER_SCREENS = {
  settings: true,
  applications: true,
  review: true,
  admin_tasks: true,
  checkin: true,
  manager_hub: true,
};

export function screenOf(hash) {
  return SCREENS[routeName(hash)] || "";
}

export function roleOf(screen) {
  if (!screen) return "";
  return ORGANIZER_SCREENS[screen] ? "organizer" : "participant";
}

function roleAlreadyOpen(input, role) {
  if (input.openedRoles && typeof input.openedRoles === "object") {
    return Boolean(input.openedRoles[role]);
  }
  return Boolean(input.openedVisit);
}

export function controlOf(hash) {
  return CONTROLS[routeName(hash)] || "";
}

function mintPrefix() {
  const alphabet = "abcdefghijklmnopqrstuvwxyz0123456789";
  let out = "e";
  try {
    const cryptoObj = globalThis.crypto;
    if (cryptoObj && typeof cryptoObj.getRandomValues === "function") {
      const bytes = new Uint8Array(10);
      cryptoObj.getRandomValues(bytes);
      for (const value of bytes) out += alphabet[value % alphabet.length];
      return out;
    }
  } catch (_) {
    // старый браузер или тестовый DOM без crypto
  }
  for (let i = 0; i < 10; i += 1) {
    out += alphabet[Math.floor(Math.random() * alphabet.length)];
  }
  return out;
}

function body(kind, screen, button, uiVersion, eventId) {
  const row = { kind, screen, event_id: eventId, ui_version: uiVersion || "unknown" };
  if (button) row.button = button;
  return row;
}

export function planVisit(input) {
  const idle = Number(input.idleMs || IDLE_MS);
  const hidden = input.visibility && input.visibility !== "visible";
  const stale = input.hash && input.currentHash && input.hash !== input.currentHash;
  const skip = hidden || input.preview || input.error || input.background || stale || !input.rendered;
  if (skip) return { skip: true, open: null, screen: null, sessionBreak: false };
  const now = Number(input.now || 0);
  const last = Number(input.lastActivity || 0);
  const sessionBreak = Boolean(last) && now - last >= idle;
  const screen = input.screen || screenOf(input.hash);
  if (!screen) return { skip: true, open: null, screen: null, sessionBreak };
  const role = roleOf(screen);
  const open = !roleAlreadyOpen(input, role) || sessionBreak
    ? body("app_open", screen, null, input.uiVersion, input.openEventId)
    : null;
  const shown = body("screen", screen, null, input.uiVersion, input.screenEventId);
  return { skip: false, open, screen: shown, sessionBreak };
}

export function planPress(input) {
  if (input.visibility && input.visibility !== "visible") return null;
  if (input.preview || input.background) return null;
  const named = BUTTON_SCREEN[input.button] ? input.button : "";
  const button = named || controlOf(input.hash);
  const screen = BUTTON_SCREEN[button] || "";
  if (!screen || !button) return null;
  return body("button", screen, button, input.uiVersion, input.eventId);
}

export function createVisit(options = {}) {
  const prefix = String(options.prefix || mintPrefix());
  let serial = 0;
  const openedRoles = { participant: false, organizer: false };
  let lastActivity = 0;
  let pendingHash = "";
  let lastPressKey = "";
  let lastPressAt = null;

  function eventId() {
    serial += 1;
    const id = `${prefix}${serial.toString(36)}`;
    return id.length >= 8 ? id.slice(0, 64) : `${prefix}x${serial.toString(36)}`.slice(0, 64);
  }

  function quiet() {
    return { post: [], activity: lastActivity };
  }

  function render(input) {
    const now = Number(input.now || 0);
    const hidden = input.visibility && input.visibility !== "visible";
    const blocked = input.preview || input.error || input.background || !input.rendered;
    if (blocked) {
      if (!hidden) pendingHash = "";
      return quiet();
    }
    const draft = planVisit({
      visibility: input.visibility,
      preview: false,
      rendered: true,
      error: false,
      background: false,
      hash: input.hash,
      currentHash: input.currentHash,
      screen: input.screen || "",
      now,
      lastActivity,
      openedRoles: { participant: openedRoles.participant, organizer: openedRoles.organizer },
      idleMs: input.idleMs,
      uiVersion: input.uiVersion || options.uiVersion,
      openEventId: "placeholder",
      screenEventId: "placeholder",
    });
    if (draft.skip) {
      const stale = input.hash && input.currentHash && input.hash !== input.currentHash;
      if (hidden && !stale && screenOf(input.hash)) pendingHash = input.hash;
      return quiet();
    }
    const plan = planVisit({
      visibility: input.visibility,
      preview: false,
      rendered: true,
      error: false,
      background: false,
      hash: input.hash,
      currentHash: input.currentHash,
      screen: input.screen || "",
      now,
      lastActivity,
      openedRoles: { participant: openedRoles.participant, organizer: openedRoles.organizer },
      idleMs: input.idleMs,
      uiVersion: input.uiVersion || options.uiVersion,
      openEventId: eventId(),
      screenEventId: eventId(),
    });
    pendingHash = "";
    lastActivity = now;
    if (plan.sessionBreak) {
      openedRoles.participant = false;
      openedRoles.organizer = false;
    }
    if (plan.open) openedRoles[roleOf(plan.open.screen)] = true;
    return { post: [plan.open, plan.screen].filter(Boolean), activity: lastActivity };
  }

  function reveal(input) {
    if (input.visibility && input.visibility !== "visible") return quiet();
    const now = Number(input.now || 0);
    const idle = Number(input.idleMs || IDLE_MS);
    const due = Boolean(lastActivity) && now - lastActivity >= idle;
    const hash = pendingHash || input.hash;
    const pendingRole = roleOf(screenOf(hash));
    if (!pendingHash && pendingRole && openedRoles[pendingRole] && !due) return quiet();
    if (!hash) return quiet();
    return render({
      ...input,
      hash,
      currentHash: input.currentHash || hash,
      visibility: "visible",
      rendered: true,
      error: false,
      preview: false,
      background: false,
    });
  }

  function press(input) {
    const now = Number(input.now || 0);
    const draft = planPress({
      visibility: input.visibility,
      preview: input.preview,
      background: input.background,
      hash: input.hash,
      button: input.button,
      uiVersion: input.uiVersion || options.uiVersion,
      eventId: "placeholder",
    });
    if (!draft) return quiet();
    const key = `${draft.screen}\n${draft.button}`;
    if (key === lastPressKey && now === lastPressAt) return quiet();
    const row = planPress({
      visibility: input.visibility,
      preview: input.preview,
      background: input.background,
      hash: input.hash,
      button: input.button,
      uiVersion: input.uiVersion || options.uiVersion,
      eventId: eventId(),
    });
    lastPressKey = key;
    lastPressAt = now;
    lastActivity = now;
    return { post: row ? [row] : [], activity: lastActivity };
  }

  return { render, reveal, press, prefix: () => prefix };
}
