// «Рейтинг» (D-19): плита со своим местом (план 23.1-06 — та же система, что и остальные семь
// делегатских экранов; своего места ещё нет -> плиты нет вовсе, экран начинается подиумом),
// подиум топ-3, плоские строки мест 4–10, закреплённая своя строка («ещё N монет до M-го
// места» либо факт лидерства) и обезличенный хвост «ещё K участников» — имена за пределами
// топ-10 в DOM не попадают (T-19.1-18). Топ-1 у самого зрителя — хаптик успеха (все уровни) и
// конфетти (только motion "full").

import { chromeText, flatRow, emptyState, guardedRender } from "../ui.js";
import { unitFor } from "../units.js";
import { icon } from "../icons.js";
import { confetti, haptic, stagger } from "../motion.js";

function placeClass(rank) {
  if (rank === 1) return "first";
  if (rank === 2) return "second";
  return "third";
}

function podiumPlace(h, item) {
  const cls = placeClass(item.rank);
  return h("div", { class: `podium-place ${cls}` },
    h("span", { class: "rank-badge", text: String(item.rank) }),
    cls === "first" ? icon("trophy") : null,
    h("div", { class: "name", text: item.name }),
    h("div", { class: "balance", text: String(item.balance) }),
  );
}

function podium(h, top) {
  const wrap = h("div", { class: "podium", "data-count": String(top.length) });
  for (const item of top) wrap.append(podiumPlace(h, item));
  return wrap;
}

function rankRow(h, item) {
  return flatRow(h, {
    leadText: `${item.rank}.`,
    title: item.name,
    trailing: h("span", { text: String(item.balance) }),
    cls: item.is_me ? "me" : "",
  });
}

function pinnedRow(h, board) {
  const me = board.me || {};
  const wrap = h("div", { class: "card pinned" });
  if (me.rank == null) {
    wrap.append(
      h("span", { class: "name", text: chromeText("not_ranked", "Ты пока не в рейтинге") }),
      h("span", { class: "balance", text: String(me.balance == null ? 0 : me.balance) }),
    );
    return wrap;
  }
  const label = h("div", {}, h("div", { class: "name", text: chromeText("you_rank", "Ты {rank}-й", { rank: me.rank }) }));
  if (me.rank === 1) {
    label.append(h("div", { class: "faint", text: chromeText("leader", "Лидер рейтинга") }));
  } else {
    const above = board.items.find((it) => it.rank === me.rank - 1);
    if (above) {
      const gap = Math.max(0, above.balance - (me.balance || 0));
      label.append(h("div", { class: "faint" },
        chromeText("gap_lead", "ещё "),
        h("span", { class: "gap-amount", text: String(gap) }),
        chromeText("gap_tail", " {unit} до {place}-го места", {
          unit: unitFor(gap, board.unit || ""),
          place: above.rank,
        }),
      ));
    }
  }
  wrap.append(label, h("span", { class: "balance", text: String(me.balance) }));
  return wrap;
}

// Quick 260911-5ij (W2, Пилар 6): тело прежнего render() — вызывается ТОЛЬКО через
// guardedRender (см. export ниже). Внутренняя load() уже перерисовывает root целиком (в т.ч.
// на клик «Обновить» пустого состояния) — обёртка ставится только на render, load остаётся
// как есть (её собственный повторный отказ по-прежнему не ловится — тот же необработанный
// промис, что и раньше; не в объёме этой волны).
async function draw(root, params, ctx) {
  const { h, api, me } = ctx;

  let hub = {};
  try { hub = await api("/hub"); } catch (_) {
    // Пятый источник подписей не заводим (см. hub.js) — отказ ручки обвязки не роняет
    // экран, своего места без надзаголовка/единицы не рисуем вовсе (см. ниже).
  }

  async function load() {
    root.replaceChildren(h("div", { class: "loading", text: chromeText("loading", "Загрузка…") }));
    const board = await api("/leaderboard?limit=50");

    const myRank = board.me && board.me.rank != null ? board.me.rank : null;
    root.replaceChildren(...[
      myRank == null ? null : h("section", { class: "plate plate--list plate--rank" },
        h("div", { class: "plate-eyebrow", text: hub.rank_eyebrow || "" }),
        h("div", { class: "plate-row" },
          h("span", { class: "plate-big", text: String(myRank) }),
          h("span", { class: "plate-sub", text: hub.rank_unit || "" }),
        ),
      ),
    ].filter(Boolean));

    const rankNote = [board.season, board.earn_note].filter(Boolean).join(" ");
    if (rankNote) root.append(h("p", { class: "muted", text: rankNote }));

    if (!board.items.length) {
      root.append(emptyState(h, {
        me,
        text: board.empty_text || "",
        action: h("button", { class: "btn secondary", type: "button", text: chromeText("refresh", "Обновить"), onClick: load }),
      }));
      return;
    }

    const top = board.items.slice(0, 3);
    const podiumEl = podium(h, top);
    root.append(podiumEl);

    const restRows = board.items.slice(3, 10);
    if (restRows.length) {
      const list = h("div", { class: "flat-list flush" });
      for (const item of restRows) list.append(rankRow(h, item));
      stagger(list);
      root.append(list);
    }

    const tailCount = Math.max(0, board.total - 10);
    if (tailCount > 0) {
      root.append(h("div", { class: "rank-tail", text: chromeText("tail", "ещё {n} участников", { n: tailCount }) }));
    }

    root.append(pinnedRow(h, board));

    if (board.me && board.me.rank === 1) {
      haptic("success");
      const firstPlace = podiumEl.querySelector(".podium-place.first");
      confetti(firstPlace || podiumEl);
    }
  }

  await load();
}

export async function render(root, params, ctx) {
  await guardedRender(root, ctx, () => draw(root, params, ctx));
}
