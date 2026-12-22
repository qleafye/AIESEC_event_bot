(() => {
  "use strict";

  const query = document.querySelector("#query");
  const results = document.querySelector("#results");
  const status = document.querySelector("#status");
  const clear = document.querySelector("#clear");
  const steps = [...document.querySelectorAll(".step")];
  const bodyOf = (step) => [...step.children].filter((part) => !part.classList.contains("step-actions"));
  const textOf = (step) => bodyOf(step).map((part) => part.innerText).join("\n\n").trim();

  const contents = document.querySelector(".contents details");
  const desktop = window.matchMedia("(min-width: 56rem)");
  contents.open = desktop.matches || location.hash === "#contents";
  desktop.addEventListener("change", (event) => { contents.open = event.matches; });
  document.addEventListener("click", (event) => {
    if (event.target.closest('a[href="#contents"]')) contents.open = true;
  });
  let contentsBeforePrint;
  window.addEventListener("beforeprint", () => {
    contentsBeforePrint = contents.open;
    contents.open = true;
  });
  window.addEventListener("afterprint", () => { contents.open = contentsBeforePrint; });

  const stop = new Set("а в во где для до и из или как когда кто ли мне на над не но о об от по под при с со у что чтобы это".split(" "));
  const phrases = [
    [/чек[\s‐‑–—-]+ин(?!\p{L})|check[\s-]+in\b/gu, "чекин"],
    [/еще\s+раз/gu, "повторно"],
    [/по\s+одн(?:ой|ому)(?!\p{L})/gu, "поодной"],
    [/(?:без|нет|при\s+отсутствии)\s+(?:интернет|сет[ьи]|связ[ьи]|соединени)\p{L}*/gu, "офлайн"],
    [/(?:интернет|связ)\p{L}*\s+(?:пропал\p{L}*|нет)/gu, "офлайн"],
    [/(провер\p{L}*\s+(?:соединени|связь)\p{L}*)/gu, "$1 офлайн"],
    [/без\s+(qr)\s+или\s+(?:телефон|смартфон)\p{L}*/gu, "$1 безтелефона"],
    [/(?:(?:участник|делегат|гост[ьяи])\p{L}*\s+)?(?:без|нет)\s+(?:телефон|смартфон|камер)\p{L}*/gu, "безтелефона"],
    [/(?:телефон|смартфон)\p{L}*\s+(?:разрядил\p{L}*|сел[аи]?)/gu, "безтелефона"],
    [/(?:разрядил\p{L}*|сел[аи]?)\s+(?:телефон|смартфон)\p{L}*/gu, "безтелефона"],
  ];
  const awaitingDecision = /(?:не\s+(?:провер|подтверд|засчит)|(?:жд[её]т|ожидает|нет)\s+(?:провер|подтверж)|на\s+проверке)/iu;
  const aliases = [
    /^(?:(?:за|пере)?регистр|анкет|заявк)/u,
    /^(?:оплат|платеж|квитанц)|^чек(?:а|у|ом|е|и|ов|ам|ами|ах)?$/u,
    /^(?:деньг|денег|денежн|сумм|реквизит|платеж|перевод)/u,
    /^(?:чекин|отметк|отмеч|посещен|явк)/u,
    /^(?:пропуск|билет|qr|куар)/u,
    /^(?:помощ|поддерж|sos)/u,
    /^(?:соревнован|конкурс|турнир|состязан)/u,
    /^недел/u,
    /^(?:измен|исправ|редакт|отредакт|правк|поменя|обнов)/u,
    /^(?:закры|выключ|отключ|приостанов)/u,
    /^(?:провер|модерир|подтвержд|подтверд)/u,
    /^(?:отказ|отклон)/u,
    /^(?:отмен|восстанов|возвращ|вернут|переоткры)/u,
    /^(?:отбор|отбир|рассмотрен|рассматрив)/u,
    /^(?:участник|делегат|гост[ьяи])/u,
    /^(?:безтелефона|разряд|батаре)/u,
    /^(?:офлайн|оффлайн|offline|безсети|автоном)/u,
    /^(?:повтор|снова|заново|дубл|переотправ|перевыпус|продубли)/u,
    /^(?:отправ|присл|высла|переотправ|переда|загруз|прикреп)/u,
    /^(?:менеджер|модератор|сотрудник|организатор|администратор|ответственн)/u,
  ];

  // These labels summarize actions described in the organizer's source sections.
  const organizerTopics = {
    "ambassadors-как-устроена-волна-амбассадоров": "недельный конкурс соревнование волна",
    "organizers-анкета": "изменить срок приема закрыть регистрацию город петербург дата",
    "moderator-чеки": "проверка чека модерация квитанция оплата",
    "moderator-как-найти-участника-после-решения": "отменить отказ восстановить одобрить отклоненную заявку",
    "moderator-когда-придёт-уведомление-о-заявке": "уведомления новые анкеты по одной",
    "organizers-заявки": "правила автоотказа настроить конструктор",
    "moderator-заявки-в-mini-app": "отбор анкет заявки",
  };

  function words(text) {
    let normalized = text.toLowerCase().replaceAll("ё", "е");
    for (const [pattern, vocabularyWord] of phrases) {
      normalized = normalized.replace(pattern, vocabularyWord);
    }
    return (normalized.match(/[\p{L}\p{N}]+/gu) || []).filter((word) => !stop.has(word));
  }

  function analyze(word) {
    const stem = word.length > 3 && /^[а-я]+$/u.test(word)
      ? word.replace(/(?:иями|ами|ями|ыми|ими|ого|его|ому|ему|иях|ение|ания|ить|ать|ять|ый|ий|ой|ая|яя|ое|ее|ые|ие|ую|юю|ом|ем|ам|ям|ах|ях|ов|ев|ей|ся|сь|[аеийоуыьяю])$/u, "")
      : word;
    return {word, stem: stem.length > 2 ? stem : word, aliases: aliases.filter((pattern) => pattern.test(word))};
  }

  function index(text) {
    const terms = [...new Set(words(text))].map(analyze);
    return {
      words: new Set(terms.map((term) => term.word)),
      stems: new Set(terms.map((term) => term.stem)),
      aliases: new Set(terms.flatMap((term) => term.aliases)),
    };
  }

  function match(term, entry) {
    if (entry.words.has(term.word)) return 6;
    if (entry.stems.has(term.stem)) return 5;
    return term.aliases.some((alias) => entry.aliases.has(alias)) ? 3 : 0;
  }

  const vocabulary = steps.map((step) => {
    const heading = step.querySelector("h2, h3, h4, h5, h6");
    const body = bodyOf(step).filter((part) => part !== heading).map((part) => part.textContent).join(" ");
    return {
      heading,
      headingWords: index(heading.textContent),
      bodyWords: index(body),
      pending: awaitingDecision.test(heading.textContent + " " + body),
      topics: index(organizerTopics[heading.id] || ""),
    };
  });

  function rank(terms, entry, pending) {
    const useTopics = terms.length > 1;
    let score = 0;
    let coverage = 0;
    let confirmed = 0;
    for (const term of terms) {
      const heading = match(term, entry.headingWords);
      const body = match(term, entry.bodyWords);
      const topic = useTopics ? match(term, entry.topics) : 0;
      if (heading || body || topic) coverage++;
      if (heading || topic) confirmed++;
      score += Math.max(heading * 3, body, topic * 4) + (heading ? 2 : 0);
    }
    // A partial match is useful only for longer questions with a matching section title or topic.
    if (coverage !== terms.length && (coverage < 2 || coverage / terms.length < .75 || !confirmed)) return 0;
    return coverage * 20 + score + (pending && entry.pending ? 6 : 0);
  }

  function findSteps() {
    const terms = [...new Set(words(query.value))].map(analyze);
    const pending = awaitingDecision.test(query.value);
    const active = query.value.trim() !== "";
    clear.hidden = !query.value;
    status.hidden = !active;
    results.replaceChildren();
    results.hidden = true;
    if (!active) {
      status.textContent = "";
      return;
    }
    const matches = terms.length
      ? vocabulary.map((entry) => ({...entry, score: rank(terms, entry, pending)}))
        .filter((entry) => entry.score > 0).sort((a, b) => b.score - a.score)
      : [];
    const found = matches.slice(0, 8);
    status.textContent = found.length
      ? "Найдено шагов: " + matches.length + (matches.length > found.length ? ". Показаны первые " + found.length + "." : "")
      : "Шаги не найдены. Измените запрос или очистите поиск.";
    for (const {heading} of found) {
      const row = document.createElement("li");
      const link = document.createElement("a");
      link.href = "#" + heading.id;
      link.textContent = heading.textContent;
      row.append(link);
      results.append(row);
    }
    results.hidden = !found.length;
  }

  query.addEventListener("input", findSteps);
  clear.addEventListener("click", () => {
    query.value = "";
    findSteps();
    query.focus();
  });

  const dialog = document.querySelector("#copy-fallback");
  const copyText = document.querySelector("#copy-text");
  const copyStatus = document.querySelector("#copy-status");
  document.querySelector("#copy-close").addEventListener("click", () => dialog.close());
  dialog.addEventListener("close", () => { copyText.value = ""; });
  for (const step of steps) {
    const button = step.querySelector(".copy");
    let feedback;
    button.addEventListener("click", async () => {
      const text = textOf(step);
      try {
        await navigator.clipboard.writeText(text);
        window.clearTimeout(feedback);
        button.textContent = "Скопировано";
        copyStatus.textContent = "Текст шага скопирован.";
        feedback = window.setTimeout(() => { button.textContent = "Копировать шаг"; }, 1600);
      } catch {
        copyText.value = text;
        dialog.showModal();
        copyText.focus();
        copyText.select();
      }
    });
  }

  const guide = document.querySelector(".guide");
  const notes = document.querySelector("#notes");
  const storage = document.querySelector("#storage");
  const key = ["yl27-notes", guide.dataset.role, guide.dataset.revision, location.pathname].join(":");
  const warning = "Автосохранение недоступно. Скачайте HTML, чтобы сохранить заметки.";
  if (notes.hasAttribute("data-embedded")) {
    notes.value = decodeURIComponent(notes.dataset.embedded);
    storage.textContent = "Это копия с заметками. Чтобы сохранить изменения, скачайте её снова.";
  } else {
    try {
      notes.value = localStorage.getItem(key) ?? "";
      notes.addEventListener("input", () => {
        try {
          localStorage.setItem(key, notes.value);
        } catch {
          storage.textContent = warning;
        }
      });
      storage.textContent = "Заметки остаются в этом браузере. Для переноса скачайте HTML.";
    } catch {
      storage.textContent = warning;
    }
  }

  document.querySelector("#save").addEventListener("click", () => {
    const doc = document.documentElement.cloneNode(true);
    doc.classList.remove("enhanced");
    doc.querySelector("#notes").dataset.embedded = encodeURIComponent(notes.value.toWellFormed());
    doc.querySelector("#query").removeAttribute("value");
    for (const id of ["#status", "#results", "#clear"]) {
      doc.querySelector(id).hidden = true;
    }
    for (const id of ["#status", "#results", "#storage", "#copy-status"]) {
      doc.querySelector(id).replaceChildren();
    }
    doc.querySelector("#copy-fallback").removeAttribute("open");
    for (const button of doc.querySelectorAll(".copy")) {
      button.textContent = "Копировать шаг";
    }
    const blob = new Blob(["<!doctype html>\n", doc.outerHTML], {type: "text/html;charset=utf-8"});
    const href = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = href;
    link.download = guide.dataset.role + "-notes.html";
    link.click();
    window.setTimeout(() => URL.revokeObjectURL(href), 1000);
  });

  document.documentElement.classList.add("enhanced");
})();
