export function visitCard(h, tg, action) {
  const link = action.bot_url ? h("a", {
    class: "hub-visit-link",
    href: action.bot_url,
    text: action.bot_link_label,
    onClick: event => {
      if (event.detail > 1) {
        event.preventDefault();
        return;
      }
      if (typeof tg?.openTelegramLink !== "function" || event.ctrlKey || event.metaKey
        || event.shiftKey || event.altKey) return;
      try {
        tg.openTelegramLink(action.bot_url);
        event.preventDefault();
      } catch (_) {
        // The native link remains available when the Telegram bridge fails.
      }
    },
  }) : null;

  return h("section", { class: "card brand hub-visit", "aria-labelledby": "hub-visit-title" },
    h("h2", { id: "hub-visit-title", class: "next-action-title", text: action.title }),
    h("p", { text: action.text }),
    link,
  );
}
