from pathlib import Path
import subprocess
import pytest
from tests._paths import REPO_ROOT


def test_focus_helpers_run_in_node():
    source = (REPO_ROOT / "miniapp/static/js/delegate_focus.js").read_text(encoding="utf-8")
    script = source.replace("export function", "function") + """
const assert = require('node:assert/strict');
assert.equal(hubStatusBody({status_screen_enabled: true, screen_body: 'one day', body: 'three days'}), 'one day');
assert.equal(hubStatusBody({status_screen_enabled: false, body: 'custom'}), 'custom');
assert.equal(hubStatusBody({status_screen_enabled: true, screen_body: '' , body: 'three days'}), '');
assert.equal(hasBalance({balance: 0}), true);
for (const value of [null, {}, {balance: NaN}, {balance: Infinity}, {balance: '0'}]) assert.equal(hasBalance(value), false);
"""
    try:
        result = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=10)
    except FileNotFoundError:
        pytest.skip("Node unavailable")
    assert result.returncode == 0, result.stderr


def test_status_screen_uses_live_actions_and_fallbacks():
    source = (REPO_ROOT / "miniapp/static/js/screens/status.js").read_text(encoding="utf-8")
    source = "\n".join(line for line in source.splitlines() if not line.startswith("import "))
    source = source.replace("export async function", "async function").replace("export function", "function")
    script = """
const assert = require('node:assert/strict');
const icon = name => ({tag:'icon', name});
const confetti = () => {};
const guardedRender = async (root, ctx, draw) => { try { await draw(); } catch (_) { root.error = true; } };
function h(tag, props = {}, ...children) { return {tag, props, children: children.filter(Boolean)}; }
function walk(node) { return [node, ...(node.children || []).flatMap(walk)]; }
""" + source + """
(async () => {
 let path, main; const root = {children:[], append(...nodes){this.children.push(...nodes)}};
 const base = {h, me:{form_access:true,sections:{form:true}}, api: async () => ({status:'approved', status_screen_enabled:true, badge:'Approved', title:'Welcome', payment:{status_label:'Receipt received', next_step:'Wait'}, next_steps:[]}), navigate:p=>path=p, setMainButton:(label, fn)=>main=[label,fn]};
 await render(root, {}, base);
 assert(walk(root).some(n => n.props?.text === 'Receipt received'));
 assert.equal(main[0], null);
 const returning = {...base, api:async()=>({status:'returning'})};
 await render({append(){}}, {}, returning); assert.equal(path, '#/form');
 const disabled = {...base, api:async()=>({status:'pending',status_screen_enabled:false})};
 await render({append(){}}, {}, disabled); assert.equal(path, '#/hub');
 const fail = {append(){}}; await render(fail, {}, {...base, api:async()=>{throw Error('offline')}}); assert(fail.error);
})().catch(err => {console.error(err); process.exitCode = 1});
"""
    try:
        result = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=10)
    except FileNotFoundError:
        pytest.skip("Node unavailable")
    assert result.returncode == 0, result.stderr


def test_real_delegate_hub_orders_actions_from_api_and_permissions():
    hub = (REPO_ROOT / "miniapp/static/js/screens/hub.js").read_text(encoding="utf-8")
    hub = hub[hub.index("async function renderDelegateHub("):hub.index("// ── хаб из одних плиток")]
    helper = (REPO_ROOT / "miniapp/static/js/delegate_focus.js").read_text(encoding="utf-8").replace("export function", "function")
    script = """
const assert = require('node:assert/strict');
class Node {
 constructor(tag, props={}, children=[]) {this.tag=tag;this.props=props;this.children=[];this.style={};this.classList={add(){},remove(){}};this.append(...children)}
 append(...nodes){for(const node of nodes.filter(Boolean)){if(node.parent) node.parent.children=node.parent.children.filter(x=>x!==node);this.children.push(node);node.parent=this}}
 querySelector(){return null}
}
const h=(tag,props,...children)=>new Node(tag,props,children);
const icon=()=>h('icon',{}), sectionTitle=(h,t)=>h('section',{text:t}), labelText=x=>x;
const flatRow=(h,o)=>h('row',o), NAV_ICONS={'#/program':'calendar'}, applyRoleScreenTexts=()=>{};
const sectionLabelsFromDom=()=>({}); let nav=[]; const visibleNav=()=>nav;
const chromeText=(k,f)=>f, countUp=()=>{}, personNode=()=>h('person',{}), unitFor=()=>'', opsCount=()=>'', statusHaptic=()=>{}, nextAction=(h,n,i)=>h('task',{id:i.id}), noticeBox=()=>({el:h('notice',{}),say(){}}), ambassadorLinkBlock=()=>h('ref',{}), haptic=()=>{};
const screenText=()=> 'Load error', errorState=()=>h('error',{});
const STATUS_TONE={pending:'accent',approved:'success',rejected:'danger',returning:'accent'};
""" + helper + hub + """
async function run(status,payment,program=true,fail=false,form=true){
 nav=[...(program?[{hash:'#/program',section:'program',delegate:true,label:'Program'}]:[]),...(form?[{hash:'#/form',section:'form',delegate:true,label:'Form'}]:[])];
 let path; const root=h('root',{}), me={is_delegate:true,form_access:true,sections:{profile:true,tasks:true,coins:false}};
 const api=async p=>{if(p==='/hub/status'){if(fail) throw Error('offline');return status} if(p==='/profile')return {payment_status:payment};if(p.startsWith('/tasks'))return {total:1,items:[{id:1}]};return {}};
 await renderDelegateHub(root,{h,me,api,navigate:p=>path=p});
 const focus=root.children[0]; const first=focus.children.find(n=>n.children.length); const button=first?.children.find(n=>n.tag==='button');
 if(button)button.props.onClick(); return {path,focus};
}
(async()=>{
 let x=await run({status:'approved',status_screen_enabled:true,tile_text:'Pay'},'not_paid');assert.equal(x.path,'#/status');
 x=await run({status:'approved',status_screen_enabled:true,tile_text:'Receipt'},'receipt_sent');assert.equal(x.path,'#/status');
 x=await run({status:'approved',status_screen_enabled:true,tile_text:'Paid'},'paid');assert.equal(x.path,'#/program');
 x=await run({status:'approved',status_screen_enabled:true,badge:'Approved'},'paid',false);assert.equal(x.path,'#/status');
 x=await run({status:'pending',status_screen_enabled:true,title:'Review'},'');assert.equal(x.path,'#/status');
 x=await run({status:'rejected',status_screen_enabled:true,title:'Rejected'},'');assert.equal(x.path,'#/status');
 x=await run({status:'returning',heading:'Return'},'',false,false,false);assert.equal(x.path,undefined);
 x=await run(null,'paid',true,true);assert.equal(x.path,undefined);
})().catch(e=>{console.error(e);process.exitCode=1});
"""
    try:
        result = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=10)
    except FileNotFoundError:
        pytest.skip("Node unavailable")
    assert result.returncode == 0, result.stderr


def test_real_hub_dispatches_delegate_and_manager_roles():
    source = (REPO_ROOT / "miniapp/static/js/screens/hub.js").read_text(encoding="utf-8")
    mark_role = source[source.index("function markHubRole("):source.index("function modeSwitch(")]
    source = mark_role + source[source.index("async function renderHub("):source.index("export async function render(")]
    script = """
const assert=require('node:assert/strict'); let result='', mode='delegate', nav=[];
const visibleNav=()=>nav, managerViewForced=()=>false, coinsShopRows=()=>[], hubMode=()=>mode;
const modeSwitch=()=>({}), renderTilesOnlyHub=async()=>{result+='tiles,'}, renderManagerHub=async()=>{result+='manager,'}, renderDelegateHub=async()=>{result+='delegate,'};
""" + source + """
(async()=>{
 const root={dataset:{},append(){},replaceChildren(){}}, h=()=>({});
 nav=[]; await renderHub(root,{h,me:{is_delegate:true,caps:[]}}); assert.equal(result,'delegate,'); assert.equal(root.dataset.hubRole,'delegate');
 result=''; await renderHub(root,{h,me:{is_delegate:false,caps:[]}}); assert.equal(result,'manager,'); assert.equal(root.dataset.hubRole,'manager');
 result=''; nav=[{delegate:false}]; mode='manager'; await renderHub(root,{h,me:{is_delegate:true,caps:[]}}); assert.equal(result,'manager,'); assert.equal(root.dataset.hubRole,'manager');
 result=''; mode='delegate'; await renderHub(root,{h,me:{is_delegate:true,caps:[]}}); assert.equal(result,'delegate,'); assert.equal(root.dataset.hubRole,'delegate');
})().catch(e=>{console.error(e);process.exitCode=1});
"""
    try:
        result = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=10)
    except FileNotFoundError:
        pytest.skip("Node unavailable")
    assert result.returncode == 0, result.stderr
