// Папка «День форума»: плоский список входов. Сценариев дня и редактора программы нет.

import { flatRow } from "../ui.js";

export function forumDayAccess(me) {
  const caps = Array.isArray(me?.caps) ? me.caps : [];
  return {
    canSeeProgram: !!me?.sections?.program,
    canEditProgram: caps.includes("settings") || caps.includes("program"),
    canScan: caps.includes("checkin") && !!me.sections?.checkin,
    canReserve: caps.includes("moderate_reg"),
    canNudge: caps.includes("broadcast"),
    canSeeLost: caps.includes("checkin"),
  };
}

export async function render(root, params, ctx) {
  const { h, navigate, me } = ctx;
  const { canSeeProgram, canEditProgram, canScan, canReserve, canNudge, canSeeLost } = forumDayAccess(me);
  const rows = [
    ...(canScan ? [{ icon: "camera", title: "Сканер QR", hash: "#/scanner" }] : []),
    ...(canSeeProgram ? [{ icon: "calendar", title: "Расписание", hash: "#/program" }] : []),
    ...(canEditProgram ? [{ icon: "pen-line", title: "Как изменить программу", hash: "#/chat/program" }] : []),
    ...(canScan ? [{ icon: "check-circle-2", title: "Отметки", hash: "#/arrivals" }] : []),
    ...(canReserve ? [{ icon: "mail", title: "Позвать резерв", hash: "#/reserve" }] : []),
    ...(canReserve ? [{ icon: "pen-line", title: "Написать", hash: "#/letter" }] : []),
    ...(canReserve ? [{ icon: "refresh-cw", title: "Перенос сканов", hash: "#/training-move" }] : []),
    ...(canReserve ? [{ icon: "undo-2", title: "Снять отказ", hash: "#/lift-reject" }] : []),
    ...(canNudge ? [{ icon: "message-circle", title: "Догонялка", hash: "#/nudge" }] : []),
    ...(canReserve ? [{ icon: "alert-triangle", title: "SOS", hash: "#/chat/sos", meta: "Пока в чате" }] : []),
    ...(canSeeLost ? [{ icon: "briefcase", title: "Находки", hash: "#/chat/lost", meta: "Пока в чате" }] : []),
  ];
  root.replaceChildren();
  if (!rows.length) {
    root.append(
      h("h1", { text: "В этом режиме пусто" }),
      h("p", { text: "Для вашей роли здесь нет строк. Если дело пропало, попросите того, кто выдаёт доступ, проверить права." }),
    );
    return;
  }
  root.append(
    h("div", { class: "flat-list" }, rows.map((row) => flatRow(h, {
      icon: row.icon,
      title: row.title,
      meta: row.meta,
      chevron: true,
      onClick: () => navigate(row.hash),
    }))),
    h("p", {
      class: "label-role list-foot",
      text: "Сборка дня без программиста появится отдельно. Здесь только входы.",
    }),
  );
}
