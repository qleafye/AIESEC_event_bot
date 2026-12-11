// Экран делегата «Контакты»: поля contact_person / contact_vk / contact_tg с сервера.
// Ссылка рисуется только для http/https. Остальное — текст.

import { emptyState, labelText, guardedRender } from "../ui.js";

function sectionLabel(section) {
  try {
    const labels = JSON.parse(document.body.dataset.sectionLabels || "{}");
    return labels[section] || "";
  } catch (_) {
    return "";
  }
}

function safeHttp(raw) {
  if (!raw) return "";
  let url = null;
  try { url = new URL(String(raw)); } catch (_) { url = null; }
  if (!url || (url.protocol !== "https:" && url.protocol !== "http:")) return "";
  return url.href;
}

function anchor(h, href, text) {
  const safe = safeHttp(href);
  if (!safe) return h("span", { text: text || "" });
  return h("a", {
    href: safe,
    target: "_blank",
    rel: "noopener noreferrer",
    text: text || safe,
  });
}

async function draw(root, _params, ctx) {
  const { h, api, me } = ctx;
  const page = await api("/contacts");
  root.append(h("h1", { text: labelText(sectionLabel("contacts")) }));
  const person = String(page.person || "").trim();
  const vk = String(page.vk_text || "").trim();
  const tg = String(page.tg_text || "").trim();
  if (!person && !vk && !tg) {
    root.append(emptyState(h, { me, text: page.empty_text || "" }));
    return;
  }
  if (person) {
    root.append(h("p", { text: page.person_label || "" }));
    root.append(h("p", {}, anchor(h, page.person_href, person)));
  }
  if (vk || tg) {
    root.append(h("p", { text: page.groups_label || "" }));
    if (vk) root.append(h("p", {}, anchor(h, page.vk_href, vk)));
    if (tg) root.append(h("p", {}, anchor(h, page.tg_href, tg)));
  }
}

export async function render(root, params, ctx) {
  await guardedRender(root, ctx, () => draw(root, params, ctx));
}
