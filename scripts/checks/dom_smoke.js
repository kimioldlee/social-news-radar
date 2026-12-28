// 融合页 DOM 桩运行时冒烟测试（由 run_checks.py 调用）
// 用法: node dom_smoke.js <html 路径>
const fs = require('node:fs'), vm = require('node:vm'), assert = require('node:assert/strict');
const page = process.argv[2];
const html = fs.readFileSync(page, 'utf8');
const pm = html.match(/<script id="payload" type="application\/json">([\s\S]*?)<\/script>/);
assert.ok(pm, '缺少 payload');
const data = JSON.parse(pm[1]);
const cm = html.match(/<script>([\s\S]*?)<\/script>/);
assert.ok(cm, '缺少内联 JS');
const code = cm[1];
const els = {};
function el() {
  const c = new Set(), v = {value:'', style:{}, children:[], dataset:{}, textContent:'', oninput:null, onchange:null, onclick:null};
  v.classList = {add:k=>c.add(k), remove:k=>c.delete(k), contains:k=>c.has(k),
    toggle(k,f){ if(f===true || (f===undefined && !c.has(k))) c.add(k); else c.delete(k); }};
  Object.defineProperty(v, 'innerHTML', {set(s){this.contents=s; this.children=[];}, get(){return this.contents||'';}});
  v.addEventListener = function(t,f){ this['on'+t]=f; };
  v.appendChild = function(x){ this.children.push(x); };
  return v;
}
const get = id => els[id] ??= el();
get('payload').textContent = JSON.stringify(data);
get('fDate').value = 'all'; get('fBaseDate').value = 'all';
const tabs = ['news','hot','similar'].map(k => { const t = el(); t.dataset.v = k; return t; });
const document = {getElementById:get, createElement:el, querySelectorAll:s => s === '.tab' ? tabs : []};
const ctx = vm.createContext({document, setInterval(){}, window:{scrollTo(){}}});
vm.runInContext(code, ctx);
assert.equal(Object.keys(data.keywords).length, 9, '标签组数应为 9');
tabs[0].onclick();
assert.ok(get('count').textContent.includes(`民生新闻 ${data.news.length} 条`), '新闻视图');
tabs[1].onclick();
assert.ok(get('count').textContent.includes(`短命热搜 ${data.hot.episodes.length} 条`), '热榜视图');
const h = data.hot.episodes.map(e => e.platform + '|' + e.title);
assert.equal(new Set(h).size, h.length, '热榜词条不应重复');
tabs[2].onclick();
const eligible = [...data.news.keys()].filter(i => {
  const k = String(i);
  return ((data.similar[k]||[]).length + (data.external_similar[k]||[]).length + (data.external_low_similar[k]||[]).length) > 0;
});
assert.ok(get('count').textContent.includes(`可选基准 ${eligible.length} 条`), '相似视图仅列有推荐基准');
assert.equal(get('fBase').children.length, eligible.length, '下拉选项数应等于有推荐基准数');
const withRec = Object.keys(data.similar).find(k => (data.similar[k]||[]).length);
if (withRec) {
  vm.runInContext(`selectBase(${withRec})`, ctx);
  assert.match(get('view').innerHTML, /相似依据/);
}
console.log(`DOM_SMOKE_OK news=${data.news.length} hot=${data.hot.episodes.length} tabs=3`);
