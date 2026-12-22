"use strict";

const $ = (id) => document.getElementById(id);
const { tree, routes, guides } = JSON.parse($("navigation-data").textContent);
const pristine = document.documentElement.cloneNode(true);
const query = $("query");
const heading = $("section-title");
const pageSize = 12;

const home = { id: "home", t: "Карта", children: [] };
const snapshot = {
  id: "snapshot",
  t: "Полный справочник",
  d: "Это снимок на 21 декабря 2026 года. Подписи, значения и доступность в нём относятся к той дате. Последующие сверки с кодом собраны в частых задачах.",
  parent: home,
  kind: "archive",
  children: [],
};
const index = new Map([[home.id, home], [snapshot.id, snapshot]]);
const searchIndex = [];
const stopWords = new Set("а бы в во где для до и из или как к мне мой на над не о об от по под при про с со у чтобы это я".split(" "));
let current = home;
let limit = pageSize;
let results = [];

function normalize(text) {
  return text.toLocaleLowerCase("ru").replace(/ё/g, "е").replace(/[^\p{L}\p{N}]+/gu, " ").trim();
}

function trail(item) {
  const path = [];
  for (let node = item; node && node !== home; node = node.parent) {
    path.unshift(node);
  }
  return path;
}

function pathText(item) {
  return trail(item).map(({ t }) => t).join(" → ") || home.t;
}

function register(item) {
  index.set(item.id, item);
  const title = normalize(item.t);
  const aliases = normalize(item.a || "");
  const content = normalize([
    item.summary, item.d, item.scope, item.right, pathText(item),
    ...(item.steps || []).map(([label]) => label),
  ].filter(Boolean).join(" "));
  searchIndex.push({
    item, title, aliases, content,
    titleWords: title.split(" "),
    aliasWords: aliases.split(" "),
    contentWords: [...new Set(content.split(" "))],
  });
  return item;
}

function addSnapshot(nodes, parent = snapshot) {
  parent.children = nodes.map(({ c = [], ...node }, position) => {
    const id = parent === snapshot ? String(position) : parent.id + "." + position;
    const item = register({ ...node, id, parent, kind: "archive" });
    addSnapshot(c, item);
    return item;
  });
}

for (const route of routes) {
  const item = register({ ...route, parent: home, kind: "verified" });
  item.children = route.steps.map(([t, d], position) => register({
    id: route.id + "/" + (position + 1), t, d, route: item, parent: item, kind: "verified", children: [],
  }));
}
addSnapshot(tree);

function tokenScore(term, { titleWords, aliasWords, contentWords }) {
  if (titleWords.includes(term)) return 12;
  if (aliasWords.includes(term)) return 8;
  const exactContent = contentWords.includes(term);
  if (term.length < 3) return exactContent ? 4 : 0;
  const fuzzy = (word) => {
    if (word.startsWith(term)) return true;
    if (term.length < 5 || word.length < 5) return false;
    const stemLength = Math.max(4, Math.min(term.length, word.length) - 2);
    return term.slice(0, stemLength) === word.slice(0, stemLength);
  };
  if (titleWords.some(fuzzy)) return 6;
  if (aliasWords.some(fuzzy)) return 5;
  if (exactContent) return 4;
  return contentWords.some(fuzzy) ? 2 : 0;
}

function find(value) {
  const phrase = normalize(value);
  const meaningful = [...new Set(phrase.split(" ").filter((word) => !stopWords.has(word) && word))];
  const terms = meaningful.length ? meaningful : phrase.split(" ").filter(Boolean);
  if (!terms.length) return [];
  const hits = [];
  for (const entry of searchIndex) {
    const matches = terms.map((term) => tokenScore(term, entry));
    if (matches.includes(0)) continue;
    const phraseBonus = entry.title === phrase ? 24
      : entry.title.includes(phrase) ? 14
      : entry.aliases.includes(phrase) ? 10
      : entry.content.includes(phrase) ? 3 : 0;
    const topic = Boolean(entry.item.steps && matches.every((score) => score >= 5));
    const routeBonus = entry.item.kind === "verified" ? (entry.item.steps ? 12 : 4) : 0;
    hits.push({
      item: entry.item, topic,
      score: matches.reduce((sum, score) => sum + score, phraseBonus + routeBonus),
    });
  }
  return hits.sort((a, b) => Number(b.topic) - Number(a.topic) || b.score - a.score).map(({ item }) => item);
}

function make(tag, body, className) {
  const element = document.createElement(tag);
  if (body) element.textContent = body;
  if (className) element.className = className;
  return element;
}

function link(text, href, className) {
  const element = make("a", text, className);
  element.href = href;
  return element;
}

function badge(kind) {
  return make("span", kind === "archive" ? "Снимок 21 декабря" : "Сверено с кодом", "source-tag " + kind);
}

function renderTrail(item) {
  const list = make("ol");
  for (const node of [home, ...trail(item)]) {
    const crumb = make("li");
    if (node === item) {
      crumb.textContent = node.t;
      crumb.setAttribute("aria-current", "page");
    } else {
      crumb.append(link(node.t, "#" + node.id));
    }
    list.append(crumb);
  }
  $("crumbs").replaceChildren(list);
}

function renderDetail(item) {
  const detail = $("detail");
  detail.replaceChildren();
  const route = item.route || (item.steps ? item : null);
  if (route) {
    detail.append(make("p", route.scope, "meta"));
  }
  if (item.summary || item.d) detail.append(make("p", item.summary || item.d));
  if (item.b) detail.append(make("p", item.b, "meta"));
  if (!route) return;
  detail.append(make("p", route.right, "meta"));
  const links = make("div", "", "detail-links");
  links.append(
    link("Руководство " + guides[route.guide].toLowerCase(), route.guide + ".html"),
    link("Раздел в снимке", "#" + route.snapshot),
  );
  for (const id of route.related || []) {
    links.append(link(index.get(id).t, "#" + id));
  }
  if (item.route) {
    const siblings = route.children;
    const next = siblings[siblings.indexOf(item) + 1];
    if (next) links.append(link("Следующий шаг", "#" + next.id));
  }
  detail.append(links);
}

function resultLabel(item) {
  if (!results.some((other) => other !== item && other.t === item.t)) return item.t;
  const context = item.kind === "archive"
    ? trail(item).slice(1, -1).map(({ t }) => t).join(" → ")
    : item.scope || item.parent.t;
  return context ? item.t + " · " + context : item.t;
}

function putRows(list, rows, searching) {
  const fragment = document.createDocumentFragment();
  for (const item of rows) {
    const row = make("li", "", "item");
    row.append(link(searching ? resultLabel(item) : item.t, "#" + item.id));
    if (searching) {
      row.append(badge(item.kind), make("p", item.scope || pathText(item), "path"));
      if (item.summary || item.d) row.append(make("p", item.summary || item.d, "snippet"));
    } else if (item.route && item.d) {
      row.append(make("p", item.d));
    }
    fragment.append(row);
  }
  list.append(fragment);
}

function updateMoreButton() {
  const more = $("more");
  more.hidden = limit >= results.length;
  more.textContent = "Показать ещё " + Math.min(pageSize, results.length - limit);
}

function render({ focus = false } = {}) {
  const value = query.value.trim();
  const searching = Boolean(value);
  $("clear").disabled = !query.value;
  $("home-panel").hidden = current !== home || searching;
  $("nav-panel").hidden = current === home && !searching;
  $("status").textContent = "";
  if ($("nav-panel").hidden) return;

  heading.textContent = searching ? "Результаты поиска" : current.t;
  $("crumbs").hidden = searching || current === snapshot;
  $("path-actions").hidden = searching;
  $("detail").hidden = searching;
  const source = $("source");
  source.hidden = searching;
  source.className = "source-tag " + (current.kind || "");
  source.textContent = current.kind === "archive" ? "Снимок 21 декабря" : "Сверено с кодом";
  $("manual-copy").hidden = true;
  $("copy-status").textContent = "";

  const items = $("items");
  items.replaceChildren();
  results = searching ? find(value) : current.children;
  if (searching) {
    $("status").textContent = "Найдено: " + results.length;
  } else {
    renderTrail(current);
    renderDetail(current);
    $("back").href = "#" + current.parent.id;
    $("direct").href = "#" + current.id;
  }
  if (results.length) {
    const steps = Boolean(current.steps && !searching);
    const list = make(steps ? "ol" : "ul", "", steps ? "items steps" : "items");
    items.append(list);
    putRows(list, results.slice(0, limit), searching);
  } else if (searching) {
    items.append(make("p", "Ничего не найдено. Попробуйте другое слово или очистите поиск."));
  } else if (current.kind === "archive" && !current.d && !current.b) {
    items.append(make("p", "Других сведений в снимке нет.", "path"));
  }
  updateMoreButton();
  if (focus) heading.focus();
}

function readHash({ focus = false } = {}) {
  let id;
  try {
    id = decodeURIComponent(location.hash.slice(1));
  } catch {
    id = "";
  }
  const destination = index.get(id);
  current = destination || home;
  query.value = history.state?.query || "";
  limit = pageSize;
  render({ focus: focus && (current !== home || Boolean(query.value)) });
  if (!destination && id && id !== "query") {
    $("status").textContent = "Раздел по этой ссылке не найден. Введите название в поиск.";
  }
  if (focus && current === home && !query.value && destination) $("tasks-title").focus();
}

function rememberSearch() {
  try {
    history.replaceState({ query: query.value }, "");
  } catch {
    // Some local-file viewers restrict session history.
  }
}

query.addEventListener("input", () => {
  limit = pageSize;
  rememberSearch();
  render();
});
document.querySelector(".skip").addEventListener("click", (event) => {
  event.preventDefault();
  query.focus();
});
$("clear").addEventListener("click", () => {
  query.value = "";
  limit = pageSize;
  rememberSearch();
  render();
  query.focus();
});
$("more").addEventListener("click", () => {
  const previous = limit;
  limit += pageSize;
  const list = $("items").firstElementChild;
  putRows(list, results.slice(previous, limit), Boolean(query.value.trim()));
  updateMoreButton();
  list.children[previous]?.firstElementChild.focus();
});

$("copy").addEventListener("click", async () => {
  const selection = current;
  const path = pathText(selection);
  try {
    await navigator.clipboard.writeText(path);
    if (current === selection) $("copy-status").textContent = "Путь скопирован.";
  } catch {
    if (current !== selection) return;
    $("copy-status").textContent = "Буфер обмена недоступен. Скопируйте выделенный путь вручную.";
    $("manual-copy").hidden = false;
    const field = $("copy-value");
    field.value = path;
    field.focus();
    field.select();
  }
});

const notes = $("notes");
const savedNotes = $("saved-notes");
if (savedNotes) {
  notes.value = JSON.parse(savedNotes.textContent);
  if (notes.value) notes.closest("details").open = true;
}
$("save").addEventListener("click", () => {
  const clone = pristine.cloneNode(true);
  let data = clone.querySelector("#saved-notes");
  if (!data) {
    data = document.createElement("script");
    data.type = "application/json";
    data.id = "saved-notes";
    clone.querySelector("#navigation-data").before(data);
  }
  data.textContent = JSON.stringify(notes.value).replace(/</g, "\\u003c");
  const blob = new Blob(["<!doctype html>\n", clone.outerHTML], { type: "text/html;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const download = link("", url);
  download.download = "YouLead27-notes.html";
  document.body.append(download);
  download.click();
  download.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
});

$("tasks-title").tabIndex = -1;
window.addEventListener("hashchange", () => readHash({ focus: true }));
readHash();
