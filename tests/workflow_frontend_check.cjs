const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { JSDOM } = require('jsdom');
const root = path.resolve(__dirname, '..');
const dom = new JSDOM(fs.readFileSync(path.join(root, 'frontend/index.html'), 'utf8'), {
  url: 'http://helm.test/#/home', runScripts: 'outside-only', pretendToBeVisual: true,
});
const { window } = dom;
const doc = window.document;
let role = 'lead';
let empty = false;
let copied = '';
let signoffs = [];
let notes = [];
const requests = [];
const unsafe = '<img src=x onerror=alert(1)> plain text';
const pull = {repo:'org/repo',number:10,title:unsafe,author:'dev',branch:'ai/fix',is_ai:true,
  ai_reasons:['branch'],checks:{overall:'passing',counts:{passing:1}},
  approvals:{required:['lead','reviewer'],approved_by:[],missing:['lead','reviewer'],stale_by:['lead'],changes_requested_by:[]},
  url:'https://github.com/org/repo/pull/10',note_count:0};
Object.defineProperty(window.navigator, 'clipboard', {configurable:true,value:{writeText:async text => {copied=text;}}});
window.fetch = async (url, options={}) => {
  requests.push({url,options});
  const result = data => ({ok:true,status:200,json:async()=>data});
  if (url === '/api/me') return result({username:role,name:role,role});
  if (url === '/api/project') return result({repos:[{full_name:'org/repo'}],profile:{},milestones:[]});
  if (url === '/api/status') return result({demo:true,notices:['Offline snapshot mode: local writes use data/demo-local.db'],last_synced:1});
  if (url === '/api/overview') return result({waiting_for_you:1,main_ci:null,open_prs:{ai:1,human:0},awaiting_approval:1,
    ai_changes_this_week:{opened:1,merged:0},open_issues:0,needs_attention:[],errors:{}});
  if (url === '/api/me/reviews') return result({items:empty?[]:[{...pull,age_hours:12,gate_status:'awaiting',
    reason:'your approval is stale after a new commit',other_reviewers:['reviewer']}]});
  if (url.startsWith('/api/prs/board')) return result({columns:{draft:[],ci:[],awaiting:[{...pull,note_count:notes.length}],ready:[],done:[]}});
  if (url.endsWith('/notes')) {
    if (options.method === 'POST') notes.push({id:notes.length+1,author:role,body:JSON.parse(options.body).body,created_at:'2026-11-28'});
    return result(options.method === 'POST' ? notes.at(-1) : {notes});
  }
  if (url.endsWith('/signoff')) {
    signoffs.push({id:signoffs.length+1,...JSON.parse(options.body),signed_by:role,created_at:'2026-11-28',verdict_at_signoff:'violation'});
    return result(signoffs.at(-1));
  }
  if (url.startsWith('/api/audit')) return result({entries:[{...pull,merged_at:'2026-11-28',verdict:'violation',
    reasons:['Missing approval'],required:['lead'],reviews:[],signoff:signoffs.at(-1)||null,signoff_history:signoffs}]});
  return result({});
};
const tick = () => new Promise(resolve=>setTimeout(resolve,25));
async function go(page) {
  const target=`#/${page}`;
  if(window.location.hash===target) await window.eval('render()');
  else window.location.hash=target;
  await tick();await tick();
}
function snapshot(name) {
  if (!process.env.HELM_PREVIEW_DIR) return;
  const directory=process.env.HELM_PREVIEW_DIR;fs.mkdirSync(directory,{recursive:true});
  const saved=new JSDOM(dom.serialize());
  saved.window.document.querySelectorAll('script,link').forEach(node=>node.remove());
  const liveFields=[...doc.querySelectorAll('textarea')];
  saved.window.document.querySelectorAll('textarea').forEach((node,index)=>{node.textContent=liveFields[index].value;});
  const style=saved.window.document.createElement('style');style.textContent=fs.readFileSync(path.join(root,'frontend/style.css'),'utf8');
  saved.window.document.head.append(style);
  fs.writeFileSync(path.join(directory,`${name}.html`),saved.serialize());
}
async function run() {
  window.eval(fs.readFileSync(path.join(root,'frontend/app.js'),'utf8'));await tick();await tick();
  const nav=[...doc.querySelectorAll('.nav-link')].map(node=>node.textContent);
  assert.equal(nav[nav.indexOf('Pull requests')+1],'My reviews');
  assert.match(doc.querySelector('.overview-grid').textContent,/Waiting for you: 1/);
  await go('my-reviews');
  assert.match(doc.querySelector('.review-reason').textContent,/stale after a new commit/);
  assert.equal(doc.querySelector('a[href="https://github.com/org/repo/pull/10"]').textContent,'Review on GitHub');
  assert.equal(doc.querySelectorAll('img,svg').length,0);
  doc.querySelector('.copy-reminder').click();await tick();
  assert.equal(copied,`Hi reviewer, PR #10 '${unsafe}' is waiting for your review: ${pull.url}`);
  window.navigator.clipboard.writeText=async()=>{throw Error('denied');};
  doc.querySelector('.copy-reminder').click();await tick();
  assert.equal(doc.querySelector('textarea[aria-label="Reminder text"]').value,copied);
  snapshot('my-reviews');
  empty=true;await go('home');await go('my-reviews');
  assert.match(doc.querySelector('.empty-state').textContent,/Nothing is waiting for you/);empty=false;
  await go('pull-requests');doc.querySelector('.notes-toggle').click();await tick();
  const noteForm=doc.querySelector('.note-form');assert.ok(noteForm);
  noteForm.querySelector('textarea').value=unsafe;
  noteForm.dispatchEvent(new window.Event('submit',{bubbles:true,cancelable:true}));await tick();await tick();
  assert.equal(doc.querySelector('.note-body').textContent,unsafe);assert.equal(doc.querySelectorAll('img').length,0);
  assert.equal(doc.querySelector('.notes-toggle').textContent,'Notes (1)');snapshot('pr-notes');
  await go('audit');
  const form=doc.querySelector('.signoff-form');assert.ok(form);
  form.querySelector('textarea').value=unsafe;
  form.dispatchEvent(new window.Event('submit',{bubbles:true,cancelable:true}));await tick();await tick();
  assert.match(doc.querySelector('.signoff-description').textContent,/Signed off by lead/);
  assert.ok(doc.querySelector('.signoff-description').textContent.includes(unsafe));
  assert.equal(doc.querySelectorAll('img').length,0);
  assert.match(doc.querySelector('.audit-summary').textContent,/1 violations, 1 signed off/);
  assert.match(doc.querySelector('.verdict').textContent,/violation/);
  doc.querySelectorAll('details').forEach(node=>{node.open=true;});snapshot('audit-signoff');
  for (const next of ['viewer','member','reviewer']) {
    role=next;await go('pull-requests');doc.querySelector('.notes-toggle').click();await tick();
    assert.equal(Boolean(doc.querySelector('.note-form')),next==='reviewer');
    if(next==='reviewer'){await go('audit');assert.equal(doc.querySelector('.signoff-form'),null);}
  }
  const writes=requests.filter(r=>r.options.method==='POST');
  assert.equal(writes.length,2);assert.ok(writes.every(r=>r.url.startsWith('/api/')));
  console.log('Workflow frontend walkthrough passed');dom.window.close();
}
run().catch(error=>{console.error(error);dom.window.close();process.exitCode=1;});
