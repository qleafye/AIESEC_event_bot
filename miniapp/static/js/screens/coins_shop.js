// Папка «Геймификация» (moderate_game) или «Баллы и магазин» (только checkin).
// Строки — те же section/cap, что NAV. Пустой список прячет папку на хабе.

import { flatRow } from "../ui.js";

const COINS_SHOP_ROWS = [
  { section: "admin_tasks", caps: ["moderate_game"], icon: "clipboard-list", title: "Задания", hash: "#/admin-tasks" },
  { section: "review", caps: ["moderate_game"], icon: "check-circle-2", title: "Проверка сдач", hash: "#/review" },
  { section: "coins", caps: ["moderate_game"], icon: "coins", title: "Баллы", hash: "#/admin-coins" },
  { section: "stats", caps: ["stats", "moderate_game"], icon: "bar-chart-2", title: "Статистика геймы", hash: "#/stats" },
  {
    shopPoint: true,
    icon: "wallet",
    title: "Стойка магазина",
    hash: "#/scanner/shop",
    meta: "Отметить выдачу.",
  },
];

function capsOf(me) {
  return me && Array.isArray(me.caps) ? me.caps : [];
}

export function coinsShopRows(me) {
  const caps = capsOf(me);
  const sections = me && me.sections ? me.sections : {};
  return COINS_SHOP_ROWS.filter((row) => {
    // Стойка — только серверный флаг (раздел checkin, moderate_game и точка shop уже внутри).
    // Одного права checkin мало: без флага строка скрыта.
    if (row.shopPoint) return me != null && me.shop_point_available === true;
    if (row.hash === "#/admin-coins") {
      const raw = me && me.manager_coins_available;
      if (!(raw != null ? raw : sections.coins)) return false;
    } else if (!sections[row.section]) return false;
    return row.caps.every((cap) => caps.includes(cap));
  });
}

export function coinsShopTitle(me) {
  return capsOf(me).includes("moderate_game") ? "Геймификация" : "Баллы и магазин";
}

export async function render(root, params, ctx) {
  const { h, navigate, me } = ctx;
  const rows = coinsShopRows(me);
  root.replaceChildren();
  if (!rows.length) {
    root.append(
      h("h1", { text: "В этом режиме пусто" }),
      h("p", { text: "Для вашей роли здесь нет строк. Если дело пропало, попросите того, кто выдаёт доступ, проверить права." }),
    );
    return;
  }
  root.append(
    h("h1", { text: coinsShopTitle(me) }),
    h("div", { class: "flat-list" }, rows.map((row) => flatRow(h, {
      icon: row.icon,
      title: row.title,
      meta: row.meta,
      chevron: true,
      onClick: () => navigate(row.hash),
    }))),
    h("p", { class: "label-role list-foot", text: "Товары и витрина остаются в чате." }),
  );
}
