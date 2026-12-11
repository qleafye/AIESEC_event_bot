// «Монеты» (зеркало экрана «🪙 Мои монеты» бота): плита с балансом (план 23.1-06 — та же
// система, что и остальные семь делегатских экранов), крупный баланс (Display-роль,
// tabular-nums, иконка coin), докручиваемый через motion.js::countUp (D-17), чип-переход на
// рейтинг справа, история операций плоскими строками (дата+причина слева, дельта справа)
// постранично с «Показать ещё» (D-07). Подписи источников приходят из API (реестр).

import { chromeText, flatRow, sectionTitle, emptyState, guardedRender } from "../ui.js";
import { unitFor } from "../units.js";
import { icon } from "../icons.js";
import { countUp } from "../motion.js";

const PAGE = 25;

function shortDate(value) {
  // "YYYY-MM-DD HH:MM:SS" -> "DD.MM" как в боте; что-то другое — как есть.
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(value || "");
  return m ? `${m[3]}.${m[2]}` : (value || "—");
}

function entryRow(h, item) {
  const delta = item.delta >= 0 ? `+${item.delta}` : String(item.delta);
  return flatRow(h, {
    title: item.reason || item.source_label,
    meta: shortDate(item.created_at),
    trailing: h("span", { class: `delta ${item.delta >= 0 ? "plus" : "minus"}` }, delta),
  });
}

// Quick 260911-5ij (W2, Пилар 6): тело прежнего render() — вызывается ТОЛЬКО через
// guardedRender (см. export ниже), чтобы отказ первого api() красил состояние ошибки, а не
// оставлял белый экран.
async function draw(root, params, ctx) {
  const { h, api, navigate, me } = ctx;
  const bal = await api("/coins/balance");

  let hub = {};
  try { hub = await api("/hub"); } catch (_) {
    // Пятый источник подписей не заводим (см. hub.js) — отказ ручки обвязки не роняет
    // экран, плита остаётся без надзаголовка/единицы.
  }

  const plateBig = h("span", { class: "plate-big", text: "0" });
  const rankChip = bal.rank == null ? null : h("button", {
    class: "chip sec plate-rank", type: "button",
    onClick: () => navigate("#/leaderboard"),
    text: bal.participants
      ? chromeText("rank_of", "{rank}-й из {total}", { rank: bal.rank, total: bal.participants })
      : chromeText("rank_ord", "{rank}-й", { rank: bal.rank }),
  });
  root.append(
    h("section", { class: "plate plate--list plate--coins" },
      h("div", { class: "plate-eyebrow", text: hub.balance_eyebrow || "" }),
      h("div", { class: "plate-row" },
        plateBig,
        h("span", { class: "plate-coin" }, icon("coin")),
        h("span", { class: "plate-sub", text: unitFor(bal.balance || 0, hub.balance_unit) }),
        rankChip,
      ),
    ),
  );
  countUp(plateBig, 0, bal.balance || 0);

  root.append(sectionTitle(h, chromeText("history", "История")));
  const list = h("div", { class: "flat-list flush" });
  const foot = h("div", { class: "list-foot" });
  root.append(list, foot);

  let offset = 0;
  async function load() {
    foot.replaceChildren(h("div", { class: "loading", text: chromeText("loading", "Загрузка…") }));
    const page = await api(`/coins/history?offset=${offset}&limit=${PAGE}`);
    for (const item of page.items) list.append(entryRow(h, item));
    offset += page.items.length;
    foot.replaceChildren();
    if (page.total === 0) {
      list.replaceChildren(emptyState(h, {
        me,
        text: page.empty_text || "",
        action: h("button", {
          class: "btn secondary", type: "button", text: chromeText("refresh", "Обновить"),
          // Quick 260911-5ij (W2): та же обёртка, что «Показать ещё» ниже — цена
          // консистентности: повтор перерисовывает экран с нуля (offset сбрасывается), а не
          // тихо зовёт load() второй раз.
          onClick: () => guardedRender(root, ctx, () => draw(root, params, ctx)),
        }),
      }));
      return;
    }
    if (offset < page.total) {
      foot.append(h("button", {
        class: "btn secondary", type: "button",
        text: chromeText("show_more", "Показать ещё ({n})", { n: page.total - offset }),
        // Quick 260911-5ij (W2): отказ на «Показать ещё» раньше был необработанным rejected
        // promise после завершения render() — тихий провал без текста и кнопки.
        onClick: () => guardedRender(root, ctx, () => draw(root, params, ctx)),
      }));
    }
  }
  await load();
}

export async function render(root, params, ctx) {
  await guardedRender(root, ctx, () => draw(root, params, ctx));
}
