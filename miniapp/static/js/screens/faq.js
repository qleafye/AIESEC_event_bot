// Экран #/faq — делегатский список «вопрос → ответ» (quick 260906-8uq, задача 5). Форма —
// свёрточная половина screens/questions.js: без пагинации (пунктов десятки, не сотни),
// раскрытие ответа по нажатию на строку (chevron-right/chevron-down), пустое состояние —
// текст из реестра (`faq_empty_text`, тот же ключ, что читает бот), никогда не пустой экран.
// Правило видимости (город делегата, перекрытие общего пункта городским) — на сервере
// (`services/faq.py` через `miniapp/routers/faq.py`), клиент только рисует готовый список.

import { flatRow, emptyState, labelText, guardedRender } from "../ui.js";
import { icon } from "../icons.js";
import { stagger } from "../motion.js";

// Та же форма, что screens/questions.js::sectionLabel — подпись раздела из реестра
// (`body.dataset.sectionLabels`, miniapp/routers/page.py::section_labels), не литерал.
function sectionLabel(section) {
  try {
    const labels = JSON.parse(document.body.dataset.sectionLabels || "{}");
    return labels[section] || "";
  } catch (_) {
    return "";
  }
}

// Ответ FAQ — обычный текст. Ссылки http/https (и www.) становятся якорями; javascript: и data:
// остаются текстом. Протокол собирается без литерала схемы с двумя слэшами — сторож внешних URL.
const FAQ_LINK_RE = /(?:https?:\/\/|www\.)[^\s<>"']+/gi;

function safeHref(raw) {
  const trimmed = String(raw || "").replace(/[),.;]+$/, "");
  const tail = String(raw || "").slice(trimmed.length);
  let href = trimmed;
  if (href.toLowerCase().startsWith("www.")) href = "https:" + "//" + href;
  let url = null;
  try { url = new URL(href); } catch (_) { url = null; }
  const safe = url && (url.protocol === "https:" || url.protocol === "http:") ? url.href : "";
  return { trimmed, tail, safe };
}

function linkOrText(h, raw) {
  const { trimmed, tail, safe } = safeHref(raw);
  if (!safe) return document.createTextNode(raw);
  const link = h("a", {
    href: safe,
    target: "_blank",
    rel: "noopener noreferrer",
    text: trimmed,
  });
  if (!tail) return link;
  return h("span", {}, link, document.createTextNode(tail));
}

function managerLink(h, manager) {
  if (!manager || !manager.href || !manager.label) return null;
  return h("a", { class: "btn faq-contact", href: manager.href, text: manager.label });
}

function answerNodes(h, raw) {
  const text = String(raw || "");
  const frag = document.createDocumentFragment();
  let last = 0;
  FAQ_LINK_RE.lastIndex = 0;
  let match;
  while ((match = FAQ_LINK_RE.exec(text)) !== null) {
    if (match.index > last) frag.append(document.createTextNode(text.slice(last, match.index)));
    frag.append(linkOrText(h, match[0]));
    last = match.index + match[0].length;
  }
  if (last < text.length || frag.childNodes.length === 0) {
    frag.append(document.createTextNode(text.slice(last)));
  }
  return frag;
}

// Quick 260911-5ij (W2, Пилар 6): тело прежнего render() — вызывается ТОЛЬКО через
// guardedRender (см. export ниже). Своя копия isAuthError и литерал ошибки снесены — общая
// обёртка смотрит и на reason (503+miniapp_off), а не только на код статуса целиком.
async function draw(root, params, ctx) {
  const { h, api, me } = ctx;

  let items = [];
  let emptyText = "";
  let openId = null;
  let manager = null;
  let helpTexts = {};
  let query = "";

  const list = h("div", { class: "flat-list" });
  const search = h("input", { class: "input", type: "search", "aria-label": 'Поиск по вопросам и ответам' });
  search.addEventListener("input", () => { query = search.value.trim().toLocaleLowerCase(); renderList(); });
  root.append(h("h1", { text: labelText(sectionLabel("faq")) }), search, list);

  function faqRow(item) {
    const isOpen = openId === item.id;
    const row = flatRow(h, {
      title: item.question,
      trailing: icon(isOpen ? "chevron-down" : "chevron-right"),
      onClick: () => { openId = isOpen ? null : item.id; renderList(); },
    });
    const title = row.querySelector(".flat-row-title");
    if (title) title.style.cssText += ";white-space: normal; overflow-wrap: anywhere";
    if (!isOpen) return row;
    return h("div", {}, row, h("div", { class: "flat-row-meta faq-answer" }, answerNodes(h, item.answer)));
  }

  function renderList() {
    list.replaceChildren();
    const link = managerLink(h, manager);
    const visible = items.filter(item => `${item.question} ${item.answer}`.toLocaleLowerCase().includes(query));
    if (!items.length) list.append(emptyState(h, { me, text: emptyText }));
    else if (!visible.length) list.append(emptyState(h, { me, text: helpTexts.no_results }));
    else for (const item of visible) list.append(faqRow(item));
    if (link) {
      list.append(h("p", { class: "faq-hint", text: helpTexts.contact_hint }), link);
    } else {
      list.append(h("p", { class: "faq-hint", text: helpTexts.unavailable }));
    }
  }

  const page = await api("/faq");
  items = page.items || [];
  emptyText = page.empty_text || "";
  manager = page.manager || null;
  helpTexts = page.help_texts || {};
  search.placeholder = helpTexts.search || "";
  search.setAttribute("aria-label", helpTexts.search || 'Поиск');
  renderList();
  // Квик 260915-4mw (ANIM-05): лесенка ТОЛЬКО на первой отрисовке — renderList() перерисовывает
  // список на каждое раскрытие вопроса (gotcha 6), повторный вызов stagger() внутри неё дёргал
  // бы список на каждый тап.
  stagger(list);
}

export async function render(root, params, ctx) {
  await guardedRender(root, ctx, () => draw(root, params, ctx));
}
