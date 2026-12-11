// Профиль делегата (D-08: просмотр; D-24, план 21-11: правка) — плита с монограммой и именем
// (макет mockups/04-profile.png, план 23.1-05), чипы статусов (заявка + оплата — оплата
// только при непустом payment_status_label, D-08), два раздела плоских строк («Контакты» и
// «Анкета»), заметка о приватности; кнопка «✏️ Изменить анкету» — навигация на #/form внутри
// приложения (мастер точечной правки, не deep-link в бота).

import { icon } from "../icons.js";
import { chromeText, flatRow, sectionTitle, labelText } from "../ui.js";
import { personNode } from "../person.js";

// Соответствие «ключ вопроса анкеты -> иконка строки контактов» — модульный словарь, а не
// строковое угадывание на каждый рендер; ключ вне словаря -> строка без иконки, не падаем.
const CONTACT_ICON = {
  reg_q_email: "mail",
  reg_q_phone: "smartphone",
  reg_q_work: "briefcase",
};

export async function render(root, params, ctx) {
  const { h, api, navigate, setMainButton } = ctx;
  const me = await api("/profile");

  const chips = [];
  if (me.status_label) {
    chips.push(h("span", { class: "chip status ok" }, icon("check"), h("span", { text: me.status_label })));
  }
  // D-08: чип оплаты рисуется ТОЛЬКО при непустой подписи — сервер шлёт "" при выключенном
  // модуле оплаты; макет рисует «Оплачено» безусловно, это не спецификация.
  if (me.payment_status_label) {
    chips.push(h("span", { class: "chip pay ok" }, icon("check"), h("span", { text: me.payment_status_label })));
  }
  const paymentStep = me.payment_next_step
    ? h("p", { class: "plate-sub", text: me.payment_next_step })
    : null;

  const personSub = [me.username, me.city_label].filter(Boolean).join(" · ");
  // Квик 260911-6i9: аватар/монограмма — общий сборщик person.js, второй копии логики
  // «аватар с фолбэком на монограмму» здесь больше нет (была здесь до этой правки).
  const plate = h("section", { class: "plate plate--profile" },
    personNode(h, { avatarUrl: me.avatar_url, initials: me.initials, name: me.display_name, sub: personSub }),
    chips.length ? h("hr", { class: "plate-rule" }) : null,
    chips.length ? h("div", { class: "plate-chips" }, ...chips) : null,
    paymentStep,
  );

  const sections = [];

  if (me.contacts.length) {
    sections.push(sectionTitle(h, me.contacts_eyebrow));
    sections.push(h("div", { class: "flat-list flush" },
      ...me.contacts.map((item) => flatRow(h, {
        icon: CONTACT_ICON[item.key],
        // D-04: строка уже с Lucide-иконкой слева — labelText (ui.js) снимает ведущий эмодзи
        // подписи REG_LABELS, не дублируя его рядом с иконкой (план 23.1-07).
        title: labelText(item.label),
        value: item.value,
        valueCls: "strong",
      })),
    ));
  }

  sections.push(sectionTitle(h, me.form_eyebrow));
  const formRows = [];
  if (me.form_progress_text) {
    formRows.push(flatRow(h, {
      title: me.form_progress_text,
      meta: me.form_meta_text,
      trailing: me.form_percent != null ? h("span", { class: "flat-row-num", text: `${me.form_percent}%` }) : null,
    }));
  }
  if (me.fields.length) {
    for (const f of me.fields) {
      formRows.push(flatRow(h, { title: f.label, value: f.value, valueCls: "strong" }));
    }
  } else if (!me.form_progress_text) {
    formRows.push(h("div", { class: "empty", text: chromeText("profile_empty", "Анкета пока пустая.") }));
  }
  sections.push(h("div", { class: "flat-list flush" }, ...formRows));

  const note = me.privacy_note
    ? h("p", { class: "profile-note" }, icon("lock"), h("span", { text: me.privacy_note }))
    : null;

  const actions = h("div", { class: "actions" });
  // Квик 260911-w2m: `can_edit` больше не всегда true — при закрытой правке (реестровое
  // положение "until_decision"/"never") сервер отдаёт `edit_closed_text` вместо кнопки.
  // Пустой сервером -> узла нет вовсе, своих кириллических строк здесь не заводим.
  let editClosedNote = null;
  if (me.can_edit) {
    const go = () => navigate("#/form");
    actions.append(h("button", {
      class: "btn secondary", type: "button", onClick: go,
    }, icon("pen-line"), h("span", { text: me.edit_cta_text || "" })));
    setMainButton(me.edit_cta_text || null, go);
  } else {
    setMainButton(null);
    if (me.edit_closed_text) {
      editClosedNote = h("p", { class: "profile-note" }, icon("lock"), h("span", { text: me.edit_closed_text }));
    }
  }

  // filter(Boolean): `note`/`editClosedNote` бывают null (сервер не отдал текст) —
  // `Element.append()` иначе вставил бы текстовый узел "null".
  root.append(plate, ...sections, ...[note, editClosedNote].filter(Boolean), actions);
}

export function unmount() {
  // MainButton снимает ядро при смене маршрута; здесь нечего чистить.
}
