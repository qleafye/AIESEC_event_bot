from tests._paths import REPO_ROOT
import subprocess


def test_workspace_context_and_full_chat_panel_are_guarded():
    body = (REPO_ROOT / "miniapp/static/js/screens/workspace.js").read_text(encoding="utf-8")
    assert body.index("if (data.inspecting)") < body.index('if (topic === "home")')
    assert "return;" in body[body.index("if (data.inspecting)"):body.index('if (topic === "home")')]
    assert "/admin tools" in body
    assert "data.chat_url" in body


def test_workspace_hint_with_live_render():
    script = r'''
const fs = require('fs');
(async () => {
  const source = fs.readFileSync(process.argv[1], 'utf8');
  const {render} = await import('data:text/javascript;base64,' + Buffer.from(source).toString('base64'));
  global.location = {hash:'#/hub'};
  global.sessionStorage = {getItem(){return null;}, setItem(){}};
  function h(tag, props = {}, ...children) {
    return {tag, ...props, children: children.flat().filter(Boolean),
      append(...nodes) { this.children.push(...nodes.filter(Boolean)); },
      prepend(...nodes) { this.children.unshift(...nodes); },
      replaceChildren(...nodes) { this.children = nodes; }};
  }
  const flatten = node => [node, ...(node.children || []).flatMap(flatten)];
  for (const inspecting of [false, true]) {
    let calls = 0;
    const root = h('div');
    await render(root, {topic:'home'}, {h, navigate(){}, api: async () => {
      calls++; return {inspecting, tasks:[], cities:{spb:'Петербург'}, scope:'spb', version:'1', chat_url:'https://t.me/bot'};
    }});
    const nodes = flatten(root);
    const hint = nodes.find(n => String(n.text || '').includes('/admin tools'));
    if (calls !== 1 || Boolean(hint) === inspecting) throw Error('unexpected hint or request count');
    if (!inspecting && !nodes.some(n => String(n.href || '').includes('%2Fadmin%20tools'))) throw Error('missing chat link');
  }
})().catch(e => { console.error(e); process.exit(1); });
'''
    subprocess.run(["node", "-e", script, str(REPO_ROOT / "miniapp/static/js/screens/workspace.js")], check=True)
