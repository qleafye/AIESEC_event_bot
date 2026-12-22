import assert from "node:assert/strict";
import { render } from "../miniapp/static/js/screens/status.js";

const calls = [];
const h = (tag, props, ...children) => ({
  tag, ...props, children,
  append: (...nodes) => children.push(...nodes),
  remove() {},
});
const root = {
  append: (...nodes) => calls.push(...nodes),
  replaceChildren: () => { calls.length = 0; },
};
globalThis.document = {
  documentElement: { dataset: { motion: "off" } },
  createElementNS: () => ({ setAttribute() {}, appendChild() {} }),
};

let main;
const navigation = [];
const ctx = {
  h,
  navigate: path => navigation.push(path),
  setMainButton: (text, action) => { main = { text, action }; },
};
const approved = {
  status: "approved", status_screen_enabled: true, pay_button_text: "Оплатить участие",
};
const botUrl = "https://t.me/YouLead_test_bot";
ctx.api = async () => ({
  ...approved, payment: {
    amount: 3500,
    due_label: "Оплата до 31.12.2099",
    next_step: "Если в меню бота есть «Оплата», откройте этот раздел.",
    bot_url: botUrl,
    bot_link_label: "Открыть в Телеграме",
  },
});
await render(root, {}, ctx);
const html = JSON.stringify(calls);
assert.match(html, /3500 ₽/);
assert.doesNotMatch(html, /Оплатить участие/);
assert.equal(main.text, null);
assert.deepEqual(navigation, []);
const link = calls.flatMap(node => node.children).find(node => node?.tag === "a");
assert.equal(link.text, "Открыть в Телеграме");
assert.equal(link.href, botUrl);
link.onClick({ preventDefault: () => assert.fail("browser anchor must still work without SDK") });

const telegram = [];
ctx.tg = { openTelegramLink: url => telegram.push(url) };
await render(root, {}, ctx);
const sdkLink = calls.flatMap(node => node.children).find(node => node?.tag === "a");
let prevented = false;
sdkLink.onClick({ preventDefault: () => { prevented = true; } });
assert.deepEqual(telegram, [botUrl]);
assert.equal(prevented, true);

ctx.api = async () => ({
  ...approved, payment: { status_label: "Чек на проверке", next_step: "Чек получен и ожидает проверки." },
});
await render(root, {}, ctx);
assert.match(JSON.stringify(calls), /Чек на проверке/);
assert.doesNotMatch(JSON.stringify(calls), /undefined ₽/);
assert.doesNotMatch(JSON.stringify(calls), /Открыть в Телеграме/);

ctx.api = async () => ({
  status: "rejected", status_screen_enabled: true, resubmit_button_text: "Подать снова",
});
// A rejected application is editable only with both the app capability and a visible form.
ctx.me = { form_access: false, sections: { form: true } };
await render(root, {}, ctx);
assert.equal(main.text, null);
ctx.me = { form_access: true, sections: { form: false } };
await render(root, {}, ctx);
assert.equal(main.text, null);
ctx.me = { form_access: true, sections: { form: true } };
await render(root, {}, ctx);
assert.equal(main.text, "Подать снова");
main.action();
assert.deepEqual(navigation, ["#/form"]);
