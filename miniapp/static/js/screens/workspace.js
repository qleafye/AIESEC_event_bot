// Workspace screens always fetch the actor's current city and assignment revision.
export async function render(root, params, ctx) {
  const { h, api, navigate } = ctx;
  const topic = params.topic;
  const panel = h("section", { class: "staff-desk" });
  const body = h("div");
  const notice = h("p", { role: "status" });
  root.replaceChildren(panel);
  const get = path => api("/workspace" + path, { quiet: true });
  const post = (path, data) => api("/workspace" + path, { method: "POST", body: data, quiet: true });
  const heading = text => h("h2", { text });
  const note = text => h("p", { text });
  const button = (text, fn) => h("button", { type: "button", text, onClick: async e => {
    e.currentTarget.disabled = true;
    const el = e.currentTarget;
    notice.textContent = "";
    try { await fn(); } catch (error) { failed(error); } finally { el.disabled = false; }
  }});
  function failed(error) {
    notice.textContent = error?.payload?.detail || error?.payload?.text ||
      "Не удалось выполнить действие. Проверьте город и доступ, затем обновите экран.";
    notice.append(button("Обновить", () => render(root, params, ctx)));
  }
  const pick = (options, selected) => h("select", {}, Object.entries(options).map(([key, text]) =>
    h("option", { value: key, text, selected: key === selected })));
  const field = (label, input) => h("label", {}, label, input);
  const home = () => navigate("#/desk/home");
  panel.append(notice);
  let data;
  try { data = await get(""); } catch (error) { failed(error); return; }
  const { tasks, cities, scope, version } = data;
  if (data.inspecting) {
    panel.append(note("Открыт просмотр сотрудника. Изменения отключены."),
      button("Завершить просмотр", async () => { await post("/exit", {}); await render(root, params, ctx); }));
    return;
  }
  if (topic === "home") {
    const hint = h("p", { text: "Полная панель с доступными вам разделами — в чате с ботом: отправьте /admin tools." });
    if (data.chat_url) hint.append(h("a", {
      href: data.chat_url + "?text=" + encodeURIComponent("/admin tools"),
      text: " Перейти в чат",
    }));
    panel.append(hint);
  }
  const city = pick(cities, scope);
  city.onchange = async () => {
    try {
      await post("/city", { version, value: city.value });
      location.hash = "#/desk/home";
      location.reload();
    } catch (e) { city.value = scope; failed(e); }
  };
  if (topic !== "home") panel.prepend(button("← Рабочий стол", home));
  else if (location.hash !== "#/hub") panel.prepend(button("← В приложение", () => navigate("#/hub")));
  panel.append(field("Город события", city), body);
  const link = (text, href) => h("a", { href, text });
  const chat = cmd => {
    const hint = note("В чате с ботом отправьте " + cmd);
    if (data.chat_url) hint.append(link("Перейти в чат", data.chat_url + "?text=" + encodeURIComponent(cmd)));
    return hint;
  };
  function showTasks(where, rows, preview = false) {
    where.replaceChildren();
    for (const group of new Set(rows.map(r => r.group))) {
      const section = h("div", { class: "staff-block" }, heading(group));
      for (const r of rows.filter(r => r.group === group)) {
        const label = r.title + (r.count == null ? "" : " · " + r.count);
        if (preview) section.append(note(label));
        else if (r.path) section.append(button(label, () => navigate("#/" + r.path)));
        else section.append(chat("/admin " + r.title));
      }
      where.append(section);
    }
    if (!rows.length) where.append(note("Нет доступных действий"));
  }

  async function marketing() {
    if (topic === "create") {
      const input = h("input", { placeholder: "campus_spb", maxlength: "60" });
      const result = h("div");
      body.append(heading("Создать UTM-ссылку"), field("Метка", input),
        note("Латинские буквы, цифры, дефис или подчёркивание."),
        button("Создать ссылку", async () => {
          const response = await post("/links", { value: input.value, version });
          result.replaceChildren(link(response.link, response.link));
        }), result, button("Мои ссылки", () => navigate("#/desk/mine")));
      return;
    }
    const page = async n => {
      const info = await get("/links?mode=" + topic + "&page=" + n);
      body.replaceChildren(heading(topic === "mine" ? "Мои ссылки" : "Статистика источников"));
      if (!info.rows.length) body.append(note("Пока нет ссылок"));
      for (const row of info.rows) body.append(h("div", { class: "staff-block" },
        note(row.tag + " · регистраций " + row.count), row.link && link(row.link, row.link)));
      if (n) body.append(button("Назад", () => page(n - 1)));
      if (info.more) body.append(button("Дальше", () => page(n + 1)));
    };
    await page(0);
  }

  async function walkthrough() {
    const season = h("input", { value: data.season, maxlength: "40" });
    const kind = pick({ full: "Полная", short: "Короткая", party: "Вечеринка" }, "full");
    const box = h("div");
    let expires;
    async function start() {
      const { steps, drafts } = await get("/preview?" + new URLSearchParams({ track: kind.value, season: season.value }));
      expires = Date.now() + 900000;
      function step(i, history = []) {
        if (Date.now() > expires) { box.replaceChildren(note("Сеанс завершён. Начните заново.")); return; }
        const item = steps[i];
        const shown = h("p", { class: "staff-sample", text: item.text });
        box.replaceChildren(heading(item.label), note(item.origin || "Учебный пример"), shown);
        const forward = dest => step(dest, [...history, i]);
        if (item.help) box.append(note(item.help));
        if (item.channel) {
          box.append(h("a", { class: "btn", text: item.channel.label, href: item.channel.url,
            target: "_blank", rel: "noopener noreferrer" }), note(item.channel.url));
        }
        for (const option of item.choices || []) {
          const label = option.label || option.text || String(option);
          box.append(button(label, () => {
            if (label === "Другой вуз" || label === "Другой город") {
              box.append(field("Учебный ответ", h("input", { placeholder: "Введите название" })));
            } else forward(item.next[0]);
          }));
        }
        for (const consent of item.consent || []) box.append(note(consent));
        if (item.media) box.append(note("Приветствие с фотографией"));
        if (i > 0) box.append(button("Назад", () => step(history.at(-1) ?? item.back, history.slice(0, -1))));
        for (const dest of item.next) {
          const label = item.next.length > 1 ? steps[dest].label : dest === 3 ? "Начать регистрацию" : "Следующий шаг";
          box.append(button(label, () => forward(dest)));
        }
        const editor = h("div");
        function edit(media) {
          const input = h("textarea", { rows: "5", placeholder: media ? "Идентификатор фото Telegram" : "" });
          input.value = media ? "" : item.raw;
          if (!media) input.oninput = () => { shown.textContent = input.value; };
          editor.replaceChildren(note(media ? "Общее фото приветствия" : "Было · " + item.text),
            field("Станет", input), button("Отменить", () => step(i, history)),
            button("Передать черновик на проверку", async () => {
              await post("/draft", { key: media ? "start_photo_file_id" : item.base, value: input.value, version });
              await start();
            }));
        }
        if (item.edit) box.append(button("Изменить текст", () => edit(false)));
        if (item.edit_media) box.append(button("Изменить медиа", () => edit(true)));
        box.append(editor, button("Все сценарии", menu));
      }
      function menu() {
        box.replaceChildren(note("Ответы учебные. Заявка не создаётся."));
        const selector = pick(Object.fromEntries(steps.map((s, i) => [i, s.label])), "0");
        box.append(field("Открыть шаг", selector), button("Показать", () => step(+selector.value)));
        for (const d of drafts) {
          const card = h("div", { class: "staff-block" }, heading("Черновик · " + d.author),
            note(d.key.includes("__city__") ? cities[scope] : "Все города"),
            note("Было · " + (d.before || "наследуется")), note("Станет · " + d.after));
          async function finish(value) {
            if (value === "publish" && !window.confirm("Опубликовать эту правку для указанной области?")) return;
            await post("/draft/" + d.id, { value, version });
            await start();
          }
          if (d.publish) card.append(button("Опубликовать", () => finish("publish")));
          if (d.own) card.append(button("Отозвать черновик", () => finish("cancel")));
          box.append(card);
        }
      }
      menu();
    }
    body.append(heading("Пробная регистрация"), field("Сезон", season), field("Анкета", kind),
      button("Начать заново", start), box);
    season.oninput = kind.onchange = () => box.replaceChildren(note("Начните заново с выбранным профилем."));
    await start();
  }

  async function team() {
    const { roles, labels, people, enabled, admin } = await get("/team");
    const target = h("input", { inputmode: "numeric", placeholder: "Telegram ID" });
    const card = h("div");
    const rights = codes => codes.map(c => labels[c]).join(", ") || "Нет действий";
    async function show(uid) {
      if (!Number.isSafeInteger(uid) || uid < 1) throw Error();
      const employee = await get("/team/" + uid);
      card.replaceChildren(heading(people[uid] || String(uid)), note("Сейчас · " + rights(employee.rights)));
      for (const row of employee.assignments) {
        card.append(note((roles[row.role]?.label || row.role) + " · " + (cities[row.scope] || row.scope) +
          " · " + (row.expires_at || "бессрочно")));
      }
      if (employee.example.length) card.append(button("Посмотреть интерфейс сотрудника", async () => {
        const view = await post("/team/" + uid + "/inspect", { version, value: employee.version });
        const sample = h("div");
        showTasks(sample, view.example, true);
        const preview = h("div", { "data-staff-preview": "1" },
          heading("Только чтение · " + cities[scope]), note("Учебные данные"),
          button("Вернуться в карточку", async () => { await post("/exit", {}); preview.remove(); body.hidden = false; city.disabled = false; }),
          sample);
        body.hidden = true;
        city.disabled = true;
        panel.append(preview);
      }));
      if (!enabled) { card.append(note("Выдача доступна после перехода назначений.")); return; }
      const role = pick(Object.fromEntries(Object.entries(roles).map(([k, v]) => [k, v.label])));
      const expiry = h("input", { type: "date" });
      const options = h("details", {}, h("summary", { text: "Индивидуальные права" }));
      const checks = {};
      for (const [cap, label] of Object.entries(labels)) {
        const input = pick({ base: "По роли", allow: "Добавить", deny: "Исключить" });
        checks[cap] = input;
        options.append(field(label, input));
      }
      const result = h("div");
      function fill() {
        const r = employee.assignments.find(a => a.role === role.value && a.scope === scope);
        expiry.value = r?.expires_at || "";
        for (const [cap, input] of Object.entries(checks))
          input.value = r?.deny.includes(cap) ? "deny" : r?.allow.includes(cap) ? "allow" : "base";
        result.replaceChildren();
      }
      role.onchange = fill;
      expiry.oninput = options.onchange = () => result.replaceChildren();
      fill();
      async function review(remove) {
        const list = state => Object.keys(checks).filter(key => checks[key].value === state);
        const change = { uid, scope, role: role.value, expires: expiry.value, allow: list("allow"),
          deny: list("deny"), target: employee.version, version, remove };
        const after = await post("/team/check", change);
        result.replaceChildren(heading(remove ? "После отзыва" : "После назначения"));
        for (const [c, caps] of Object.entries(after)) result.append(note((cities[c] || c) + " · " + rights(caps)));
        result.append(button("Отменить", fill), button("Сохранить", async () => {
          await post("/team", change);
          await team();
        }));
      }
      card.append(field("Роль · " + cities[scope], role), field("Действует по", expiry), options,
        button("Проверить назначение", () => review(false)), button("Проверить отзыв", () => review(true)), result);
    }
    body.replaceChildren(heading("Команда и доступы"), field("Сотрудник", target),
      button("Открыть карточку", () => show(Number(target.value))), card);
    if (admin) {
      const role = pick(Object.fromEntries(Object.entries(roles).map(([k, v]) => [k, v.label])));
      const form = h("div");
      role.onchange = () => form.replaceChildren();
      body.append(h("details", {}, h("summary", { text: "Общие профили всех городов" }), field("Профиль", role),
        button("Показать назначения", async () => {
          const key = role.value;
          const path = "/profiles/" + key;
          const profile = await get(path);
          if (role.value !== key) return;
          form.replaceChildren(heading(roles[key].label), note("Активных назначений · " + profile.affected.length));
          if (!profile.enabled) form.append(note("Профиль отключён. Изменения вступят в силу при включении."));
          for (const row of profile.affected)
            form.append(note(people[row.uid] + " · " + cities[row.scope] + " · " + (row.expires || "бессрочно")));
          const inputs = {};
          for (const [cap, label] of Object.entries(labels)) {
            const input = h("input", { type: "checkbox" });
            input.checked = profile.caps.includes(cap);
            inputs[cap] = input;
            form.append(field(label, input));
          }
          form.append(button("Изменить общий профиль", async () => {
            const caps = Object.keys(inputs).filter(k => inputs[k].checked);
            if (!window.confirm("Обновить профиль во всех городах? Новые права · " + rights(caps))) return;
            await post(path, { version, revision: profile.revision, caps });
            await render(root, params, ctx);
          }));
        }), form));
    }
    for (const [uid, label] of Object.entries(people)) body.append(button(label, () => show(Number(uid))));
  }

  try {
    if (topic === "home") {
      const rows = h("div");
      const search = h("input", { type: "search", placeholder: "Например, utm или программа" });
      const key = "staff-search-" + scope;
      search.value = sessionStorage.getItem(key) || "";
      search.oninput = () => {
        sessionStorage.setItem(key, search.value);
        showTasks(rows, tasks.filter(r => (r.title + " " + r.tags).toLowerCase().includes(search.value.trim().toLowerCase())));
      };
      body.append(heading("Рабочий стол"), note(data.stage), field("Поиск действий", search), rows);
      search.oninput();
    } else if (["mine", "sources", "create"].includes(topic)) await marketing();
    else if (topic === "team") await team();
    else if (topic === "preview") await walkthrough();
    else if (topic === "event") {
      const event = await get("/event");
      body.append(heading("Дата и время форума"), note(event.text));
      if (event.editable) {
        const inputs = {};
        body.append(note("Для календаря нужна дата именно этого города. Остальные пустые поля наследуют общие значения."));
        for (const [key, item] of Object.entries(event.fields)) {
          const hint = key === "forum_date" ? "ДД.ММ.ГГГГ" : key === "forum_timezone" ? "Europe/Moscow" : "";
          const type = ["forum_time", "forum_end_time"].includes(key) ? "time" : "text";
          const input = h("input", { type, placeholder: hint, value: item.local });
          inputs[key] = input;
          body.append(field(item.label + (item.common ? " · общее " + item.common : ""), input));
        }
        body.append(note("Дата влияет на возраст участника, QR и меню дня форума. Конец должен быть позже начала."),
          button("Сохранить для города " + cities[scope], async () => {
            const changes = {};
            for (const [key, input] of Object.entries(inputs)) {
              if (input.value !== event.fields[key].local) changes[key] = input.value;
            }
            if (!Object.keys(changes).length) { notice.textContent = "Нет изменений"; return; }
            await post("/event", { version, revision: event.revision, changes });
            await render(root, params, ctx);
          }));
      }
      if (event.settings) body.append(button("Параметры события", () => navigate("#/settings/event")));
    } else if (topic === "program") {
      const program = await get("/program");
      body.append(heading("Программа форума"), note(program.filled ? "Есть материалы" : "Программа пока пуста"),
        note(program.visible ? "Показ включён. Участники увидят заполненную программу." : "Показ участникам выключен."),
        note(program.media ? "Добавьте сессию или загрузите фото в чате." : "Добавьте сессию в чате."), chat("/program"));
    } else if (topic === "visibility" && ctx.me.caps.includes("settings")) {
      body.append(note("Этот параметр меняет видимость статистики на дашборде."),
        button("Настроить показ UTM", () => navigate("#/settings/row-rare/dashboard_block_utm")));
    } else failed();
  } catch (error) { failed(error); }
}
