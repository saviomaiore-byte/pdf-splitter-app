// Drives the wizard cards (wizard.js + email.js) in a fake DOM to prove the send step never
// advances to "salvar" unless a real send attempt happened, and that every /wizard/* call
// carries the operator session's CSRF token.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const STATIC = path.join(__dirname, '..', 'app', 'static');
const EmailCore = require(path.join(STATIC, 'email-core.js'));

class FakeElement {
  constructor(tag = 'div') {
    this.tagName = tag; this.children = []; this.style = {}; this.dataset = {};
    this.classList = {add() {}, remove() {}, toggle() {}};
    this.textContent = ''; this.className = ''; this.disabled = false; this.hidden = false;
    this.value = ''; this.open = false; this.checked = false; this.onclick = null;
  }
  append(...nodes) { this.children.push(...nodes); }
  replaceChildren(...nodes) { this.children = nodes; }
  querySelector() { return new FakeElement(); }
  querySelectorAll(selector) { return selector === 'button' ? descendants(this).filter(node => node.tagName === 'button') : []; }
  closest() { return new FakeElement(); }
  setAttribute() {} removeAttribute() {} addEventListener() {} scrollIntoView() {} focus() {} click() {}
  showModal() { this.open = true; } close() { this.open = false; }
  get isConnected() { return true; }
  get contentDocument() { return null; }
}
const descendants = node => node.children.flatMap(child => [child, ...descendants(child)]);

function harness({mode = 'live', connected = true}) {
  const elements = new Map(), observers = [], calls = [];
  const document = new EventTarget();
  document.getElementById = id => { if (!elements.has(id)) elements.set(id, new FakeElement()); return elements.get(id); };
  document.querySelector = () => new FakeElement();
  document.querySelectorAll = () => [];
  document.createElement = tag => new FakeElement(tag);
  const responses = {sendFailAt: null, confirm: true, prompt: null};
  const statusBody = () => ({provider:'Hostinger SMTP', sentCopyEnabled:true, maxMessageBytes:18 * 1024 * 1024,
    sender:EmailCore.sender.address, mode, recipients:mode === 'test' ? [...EmailCore.delivery.to] : [],
    cc:mode === 'test' ? [] : [...EmailCore.delivery.cc], configured:mode !== 'preview', connected,
    sendEnabled:mode !== 'preview', sessionActive:true, csrf:'csrf-123',
    setup:{originValid:true}});
  const reply = (body, status = 200) => ({ok:status < 300, status, json:async () => body,
    blob:async () => 'zip-blob', arrayBuffer:async () => new ArrayBuffer(4)});
  let sendCount = 0;
  async function fetch(url, options = {}) {
    calls.push({url, options});
    if (url === '/email-test/status') return reply(statusBody());
    if (url === '/wizard/verificar-caixa') return reply({found:true, token:'cand-token', sender:'a@example.com',
      receivedAt:'2026-10-01T10:00:00+00:00', filename:'09.2026.rar'});
    if (url.startsWith('/wizard/baixar-pacote')) return reply({});
    if (url === '/wizard/contatos-base') return reply({});
    if (url === '/wizard/salvar') {
      const body = JSON.parse(options.body);
      return reply({path:'J:\\x', saved:body.files.map(file => file.name), skipped:[],
        concluded:body.sendAttempted === true && mode === 'live'});
    }
    if (url === '/email-test/send') {
      sendCount++;
      if (responses.sendFailAt === sendCount) return reply({detail:'SMTP fora do ar'}, 502);
      const code = JSON.parse(options.body).messages[0].code;
      return reply({accepted:[code], skipped:[], failed:[], sentCopyWarnings:[]});
    }
    throw Error('unexpected fetch ' + url);
  }
  const manifest = {reference:'2026-09', report:'2026-10', sheetName:'planilha.xlsx',
    sources:[{name:'fat.pdf', type:'faturamento', period:'10-2026', pages:2, representatives:2}],
    attachments:[{name:'1 - A.pdf', code:'1', source:'fat.pdf'}, {name:'2 - B.pdf', code:'2', source:'fat.pdf'}]};
  const context = vm.createContext({
    document, fetch, console, EmailCore, CustomEvent, setTimeout, btoa, File, Blob, URL,
    MutationObserver: class { constructor(callback) { observers.push(callback); } observe() {} },
    requestAnimationFrame: () => {}, DOMParser: class {},
    localStorage: {getItem: () => null, setItem() {}},
    JSZip: {loadAsync: async () => ({file: name => name === 'manifest.json'
      ? {async: async () => JSON.stringify(manifest)} : name === 'planilha.xlsx' ? {} : null})},
    window: {confirm: () => responses.confirm, prompt: () => responses.prompt, addEventListener() {}},
  });
  context.window.addEventListener = () => {};
  context.addEventListener = () => {};
  for (const file of ['email.js', 'wizard.js'])
    vm.runInContext(fs.readFileSync(path.join(STATIC, file), 'utf8'), context, {filename:file});
  // The import pipeline (xlsx/pdf parsing) is covered elsewhere; stub it with a ready batch.
  vm.runInContext(`
    processContactsFile = async () => {
      contacts = new Map([['1', {code:'1', cnpj:'11111111000111', company:'A', person:'Ana', emails:['a@example.com']}],
                          ['2', {code:'2', cnpj:'22222222000122', company:'B', person:'Bia', emails:['b@example.com']}]]);
    };
    processPackageFile = async () => {
      const row = (code, cnpj, company) => ({code, cnpj, company, person:'X', fixed:100, received:0, advance:0, discount:0, total:100});
      monthly = [row('1', '11111111000111', 'A'), row('2', '22222222000122', 'B')];
      attachments = [{name:'1 - A.pdf', code:'1', bytes:new Uint8Array([37,80,68,70]), pages:1, hash:'h1'},
                     {name:'2 - B.pdf', code:'2', bytes:new Uint8Array([37,80,68,70]), pages:1, hash:'h2'}];
      manifestInfo = {reference:'2026-09', report:'2026-10', sources:${JSON.stringify(manifest.sources)},
                      attachments:${JSON.stringify(manifest.attachments)}};
      $('report').value = '2026-10'; $('reference').value = '2026-09';
      invalidate();
    };`, context);
  const panel = document.getElementById('wizard-panel');
  const title = () => descendants(panel).find(node => node.tagName === 'h2')?.textContent;
  const text = () => descendants(panel).map(node => node.textContent).join(' | ');
  const buttons = () => descendants(panel).filter(node => node.tagName === 'button');
  const settle = () => new Promise(resolve => setTimeout(resolve, 5));
  async function click(label, {force = false} = {}) {
    await settle();
    observers.forEach(callback => callback());
    const button = buttons().find(node => node.textContent === label);
    assert.ok(button, 'button "' + label + '" not on card "' + title() + '": ' + buttons().map(node => node.textContent));
    if (!force) assert.equal(button.disabled, false, 'button "' + label + '" is disabled');
    await button.onclick();
    await settle();
  }
  const run = code => vm.runInContext(code, context);
  async function toApproval() {
    await settle();
    await click('Verificar caixa de e-mail');
    await click('Sim, é esse');
    await click('Sim, desmembrar Faturamento');
    await click('Sim, seguir para Recebimento');
    await click('Sim, montar os e-mails');
    assert.match(title(), /E-mails montados/);
  }
  const approveAll = () => { run("monthly.forEach(row => reviewed.add(row.code)); render();"); observers.forEach(callback => callback()); };
  const saves = () => calls.filter(call => call.url === '/wizard/salvar').map(call => JSON.parse(call.options.body));
  const sends = () => calls.filter(call => call.url === '/email-test/send');
  return {responses, calls, title, text, buttons, click, run, toApproval, approveAll, saves, sends, settle};
}

(async () => {
  // Every /wizard/* request carries the session's CSRF token.
  {
    const h = harness({mode:'live'});
    await h.toApproval();
    const wizardCalls = h.calls.filter(call => call.url.startsWith('/wizard/'));
    assert.ok(wizardCalls.length >= 3);
    for (const call of wizardCalls) assert.equal(call.options.headers['X-CSRF-Token'], 'csrf-123', call.url);
  }

  // Without an operator session the wizard refuses to call the server at all.
  {
    const h = harness({mode:'live'});
    await h.settle();
    h.run("authState = {...authState, csrf:null};");
    await h.click('Verificar caixa de e-mail');
    assert.match(h.text(), /Entre com a conta de e-mail/);
    assert.equal(h.calls.filter(call => call.url.startsWith('/wizard/')).length, 0);
  }

  // The send button is gated on an unlocked SMTP session; a forced click stays on the send step.
  {
    const h = harness({mode:'live', connected:false});
    await h.toApproval();
    h.approveAll();
    const send = h.buttons().find(node => node.textContent === 'Posso fazer os envios?');
    assert.equal(send.disabled, true);
    assert.match(h.text(), /Entre com a conta de e-mail antes de continuar/);
    await h.click('Posso fazer os envios?', {force:true});
    assert.match(h.title(), /E-mails montados/);
    assert.equal(h.sends().length, 0);
    assert.equal(h.saves().length, 0);
  }

  // Operator cancels the confirm dialog / mistypes ENVIAR N: nothing sent, still on the send step.
  for (const [setup, pattern] of [[r => { r.confirm = false; }, /Envio cancelado/],
                                  [r => { r.prompt = 'ENVIAR 3'; }, /confirmação não confere/]]) {
    const h = harness({mode:'live'});
    await h.toApproval();
    h.approveAll();
    setup(h.responses);
    await h.click('Posso fazer os envios?');
    assert.match(h.title(), /E-mails montados/);
    assert.match(h.text(), pattern);
    assert.equal(h.sends().length, 0);
    assert.ok(!h.buttons().some(node => /salvar/i.test(node.textContent)));
  }

  // Nothing approved: the gate stays closed.
  {
    const h = harness({mode:'live'});
    await h.toApproval();
    await h.settle();
    assert.equal(h.buttons().find(node => node.textContent === 'Posso fazer os envios?').disabled, true);
  }

  // Full success: straight to the save card, and the save is flagged as a real send attempt.
  {
    const h = harness({mode:'live'});
    await h.toApproval();
    h.approveAll();
    h.responses.prompt = 'ENVIAR 2';
    await h.click('Posso fazer os envios?');
    assert.equal(h.sends().length, 2);
    assert.equal(h.title(), 'Salvar os PDFs do mês');
    await h.click('Sim, salvar nessa pasta');
    assert.equal(h.saves().length, 1);
    assert.equal(h.saves()[0].sendAttempted, true);
    assert.equal(h.title(), 'Pacote do mês concluído');
  }

  // Partial send: warning names who did NOT receive, and saving needs an explicit, confirmed choice.
  {
    const h = harness({mode:'live'});
    await h.toApproval();
    h.approveAll();
    h.responses.prompt = 'ENVIAR 2';
    h.responses.sendFailAt = 2;
    await h.click('Posso fazer os envios?');
    assert.equal(h.title(), 'Envio incompleto');
    assert.match(h.text(), /1 representante NÃO recebeu/);
    assert.match(h.text(), /2 · B — falha ou envio não iniciado/);
    assert.doesNotMatch(h.text(), /1 · A —/);
    h.responses.confirm = false;
    await h.click('Salvar mesmo assim, ciente dos 1 sem e-mail');
    assert.equal(h.title(), 'Envio incompleto');
    assert.equal(h.saves().length, 0);
    h.responses.confirm = true;
    await h.click('Salvar mesmo assim, ciente dos 1 sem e-mail');
    assert.equal(h.title(), 'Salvar os PDFs do mês');
    await h.click('Sim, salvar nessa pasta');
    assert.equal(h.saves()[0].sendAttempted, true);
  }

  // Partial send, operator goes back instead: returns to the send step, nothing saved.
  {
    const h = harness({mode:'live'});
    await h.toApproval();
    h.approveAll();
    h.responses.prompt = 'ENVIAR 2';
    h.responses.sendFailAt = 1;
    await h.click('Posso fazer os envios?');
    assert.match(h.text(), /2 representantes NÃO receberam/);
    await h.click('Voltar e tentar enviar os que faltam');
    assert.match(h.title(), /E-mails montados/);
    assert.equal(h.saves().length, 0);
  }

  // I8: the batch on screen was swapped after the wizard built it -> no send at all.
  {
    const h = harness({mode:'live'});
    await h.toApproval();
    h.approveAll();
    h.run('attachments = [...attachments];');
    h.responses.prompt = 'ENVIAR 2';
    await h.click('Posso fazer os envios?');
    assert.equal(h.title(), 'Lote alterado');
    assert.equal(h.sends().length, 0);
  }

  // Preview: no send button, an explicit "salvar sem enviar" path that never claims a send.
  {
    const h = harness({mode:'preview', connected:false});
    await h.toApproval();
    assert.ok(!h.buttons().some(node => node.textContent === 'Posso fazer os envios?'));
    await h.click('Salvar sem enviar (prévia)');
    assert.equal(h.title(), 'Salvar os PDFs do mês (prévia, sem envio)');
    await h.click('Sim, salvar nessa pasta');
    assert.equal(h.saves()[0].sendAttempted, false);
    assert.equal(h.sends().length, 0);
    assert.equal(h.title(), 'PDFs salvos · pacote não concluído');
  }

  console.log('Wizard send gating, partial-send warning, preview path, batch guard and CSRF: PASS');
})().catch(error => { console.error(error); process.exit(1); });
