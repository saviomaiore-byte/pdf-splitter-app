/* Preparação e revisão locais; o servidor define se o envio está habilitado. */
'use strict';
const C = EmailCore, $ = id => document.getElementById(id);
$('sender-summary').textContent = C.sender.address + ' · prévia para o próximo mês';
$('sender-account').textContent = C.sender.address;
// Lembra só o e-mail de quem entrou por último neste navegador (nunca a senha).
try { $('smtp-email').value = localStorage.getItem('pdf-splitter.operator.v1') || ''; } catch {}
$('test-recipients').textContent = C.delivery.cc.join(' · ');
const CONTACTS_KEY = 'pdf-splitter.contacts.v1', HISTORY_KEY = 'pdf-splitter.reviews.v1';
let contacts = new Map(), monthly = [], attachments = [], reviewed = new Set(), sentCodes = new Set(), previewCode = null, urls = [], busy = false, activeFilter = 'all';
let manifestInfo = null;
// Ordens de Repasse / Recibos de Adiantamento (as-is, no splitting) and the monthly sheet:
// save-only, never previewed or attached to an e-mail. {name, category, bytes}.
let passthroughFiles = [], monthlySheetFile = null;
// code -> [problem, ...] from the optional AI review step (wizard.js). Empty until that step runs.
let aiProblems = new Map();
let authState = {configured:false, connected:false, sessionActive:false, csrf:null};
const tell = (text, error = false) => { $('status').textContent = text; $('status').className = error ? 'notice error' : 'notice ok'; };
function restore(key, fallback) {
  try { return JSON.parse(localStorage.getItem(key) || 'null') || fallback; }
  catch { tell('Não foi possível recuperar os dados locais. Importe novamente o cadastro.', true); return fallback; }
}
try {
  for (const item of restore(CONTACTS_KEY, [])) {
    C.code(item.code); C.emails(item.emails.join(';'));
    contacts.set(item.code, item);
  }
} catch { contacts.clear(); tell('Cadastro local inválido. Importe a base novamente.', true); }
function saveContacts(next) {
  localStorage.setItem(CONTACTS_KEY, JSON.stringify([...next.values()]));
  contacts = next;
}
function invalidate() {
  reviewed.clear(); sentCodes.clear(); aiProblems.clear(); $('preview').close(); previewCode = null;
  urls.forEach(u => URL.revokeObjectURL(u)); urls = [];
}
function settings() { return {report:$('report').value, reference:$('reference').value, cc:$('cc').value, signature:$('signature').value}; }
function showSettings() { if (!$('manual-details').open) $('manual-details').showModal(); }
function issues(row) {
  const errors = [], contact = contacts.get(row.code), files = attachments.filter(a => a.code === row.code);
  if (!contact) errors.push('E-mail não cadastrado');
  else {
    if (contact.cnpj !== row.cnpj) errors.push('CNPJ diferente do cadastro');
    try { C.message(row, contact, settings()); } catch(e) { errors.push(e.message); }
  }
  if (!files.length) errors.push('Sem PDF');
  const ai = aiProblems.get(row.code);
  if (ai?.length) errors.push(...ai);
  return errors;
}
function cell(tr, value) { const el = document.createElement('td'); el.textContent = value; tr.append(el); return el; }
function render() {
  $('contacts-summary').textContent = contacts.size + ' representantes cadastrados neste navegador.';
  const summary = {total:monthly.length, ready:0, pending:0, reviewed:reviewed.size};
  for (const row of monthly) {
    if (issues(row).length) summary.pending++;
    else if (!reviewed.has(row.code)) summary.ready++;
  }
  $('metric-total').textContent = summary.total;
  $('metric-ready').textContent = summary.ready;
  $('metric-pending').textContent = summary.pending;
  $('metric-reviewed').textContent = summary.reviewed;
  for (const [name, count] of Object.entries({all:summary.total, pending:summary.pending, ready:summary.ready, reviewed:summary.reviewed})) {
    $('filter-' + name).textContent = count;
  }
  const eligible = summary.total - summary.pending;
  const progress = eligible ? Math.round(summary.reviewed / eligible * 100) : 0;
  $('progress-fill').style.width = progress + '%';
  $('progress-label').textContent = summary.total
    ? summary.reviewed + ' de ' + eligible + ' mensagens aptas revisadas · ' + summary.pending + ' pendência(s) fora do lote'
    : 'Carregue o pacote para começar.';
  const query = C.norm($('search').value);
  const filtered = monthly.filter(row => {
    const problems = issues(row), state = problems.length ? 'pending' : reviewed.has(row.code) ? 'reviewed' : 'ready';
    const contact = contacts.get(row.code);
    return (activeFilter === 'all' || activeFilter === state)
      && (!query || C.norm([row.code,row.company,contact?.person,contact?.emails.join(' ')].join(' ')).includes(query));
  });
  $('visible-count').textContent = filtered.length + (filtered.length === 1 ? ' mensagem' : ' mensagens');
  $('rows').replaceChildren();
  for (const row of filtered) {
    const tr = document.createElement('tr'), contact = contacts.get(row.code), problems = issues(row);
    const fileCount = attachments.filter(a => a.code === row.code).length;
    const nameCell = cell(tr, '');
    const company = document.createElement('strong'); company.className = 'company-name'; company.textContent = row.company;
    const code = document.createElement('span'); code.className = 'company-code'; code.textContent = 'Código ' + row.code;
    nameCell.append(company, code);
    const recipientCell = cell(tr,'');
    const recipient = document.createElement('span'); recipient.className = 'recipient-name';
    recipient.textContent = contact ? contact.emails.join('; ') : 'Não cadastrado';
    const files = document.createElement('span'); files.className = 'attachment-count';
    files.textContent = fileCount + (fileCount === 1 ? ' PDF associado' : ' PDFs associados');
    recipientCell.append(recipient,files);
    cell(tr,C.brl(row.total));
    const stateCell = cell(tr,'');
    const status = document.createElement('span');
    const state = problems.length ? 'pending' : reviewed.has(row.code) ? 'reviewed' : 'ready';
    status.className = 'status-pill status-' + state;
    status.textContent = state === 'pending' ? 'Pendente · bloqueado' : sentCodes.has(row.code) ? 'Aceito pelo SMTP' : state === 'reviewed' ? 'Revisado' : 'A conferir';
    stateCell.append(status);
    if (problems.length) {
      const detail = document.createElement('span'); detail.className = 'issue-text';
      detail.textContent = problems.join(' · '); stateCell.append(detail);
    }
    const actionCell = cell(tr,''); actionCell.className = 'row-action';
    const button = document.createElement('button');
    if (!contact || problems.some(p => p.includes('CNPJ'))) {
      button.textContent = contact ? 'Corrigir cadastro' : 'Cadastrar e-mail';
      button.className = 'button-secondary';
      button.onclick = () => {
        showSettings();
        $('contact-details').open = true;
        $('contact-code').value = row.code;
        $('load-contact').click();
        $('contact-details').scrollIntoView({behavior:'smooth',block:'start'});
        $('contact-emails').focus({preventScroll:true});
      };
    } else if (!fileCount) {
      button.textContent = 'Adicionar PDF';
      button.className = 'button-secondary';
      button.onclick = () => { showSettings(); $('attachments-file').click(); };
    } else if (problems.length) {
      button.textContent = 'Definir meses';
      button.className = 'button-secondary';
      button.onclick = () => { showSettings(); $('report').focus(); $('report').scrollIntoView({behavior:'smooth',block:'center'}); };
    } else if (sentCodes.has(row.code)) {
      button.textContent = 'Aceito pelo SMTP';
      button.disabled = true;
    } else {
      button.textContent = 'Conferir';
      button.onclick = () => showPreview(row);
    }
    button.disabled = busy || sentCodes.has(row.code); actionCell.append(button); $('rows').append(tr);
  }
  $('empty-rows').hidden = filtered.length > 0;
  $('empty-rows').querySelector('strong').textContent = monthly.length ? 'Nenhum resultado neste filtro' : 'Seu lote aparecerá aqui';
  $('empty-rows').querySelector('span:last-child').textContent = monthly.length ? 'Tente outra busca ou selecione Todos.' : 'Importe a planilha mensal para começar a conferência.';
  const unknown = attachments.filter(a => !monthly.some(r => r.code === a.code));
  $('unmatched').textContent = unknown.length ? 'PDFs sem correspondência na planilha (fora do lote): ' + unknown.map(a => a.name).join('; ') : '';
  $('unmatched').className = unknown.length ? 'error' : '';
  $('review-summary').textContent = reviewed.size + ' de ' + eligible + ' mensagens aptas revisadas.';
  $('confirm').disabled = !reviewed.size || busy;
  $('send-batch').disabled = !authState.sendEnabled || !authState.connected || busy || !monthly.some(row => reviewed.has(row.code) && !sentCodes.has(row.code) && !issues(row).length);
  $('history').replaceChildren();
  const history = restore(HISTORY_KEY, []);
  if (Array.isArray(history)) for (const item of history.slice(-30).reverse()) {
    // Uma linha por lote em colunas (data, lote, mensagens, situação); o texto continua legível sem CSS.
    const li = document.createElement('li'), at = new Date(item.at);
    const cell = (className, main, sub) => {
      const span = document.createElement('span');
      span.className = className;
      const strong = document.createElement('strong');
      strong.textContent = main;
      span.append(strong);
      if (sub) { const small = document.createElement('small'); small.textContent = sub; span.append(small); }
      return span;
    };
    const badge = document.createElement('span');
    badge.className = 'status-pill status-history';
    badge.textContent = 'Revisão confirmada · não enviado';
    li.append(cell('history-when', at.toLocaleDateString('pt-BR'), at.toLocaleTimeString('pt-BR')),
      cell('history-batch', 'Relatório ' + item.report, 'referência ' + item.reference),
      cell('history-count', item.count + (item.count === 1 ? ' mensagem' : ' mensagens')), badge);
    $('history').append(li);
  }
}
$('search').addEventListener('input',render);
$('open-settings').onclick = showSettings;
$('open-history').onclick = () => document.querySelector('.history-panel').scrollIntoView({behavior:'smooth',block:'start'});
async function refreshAuthStatus() {
  try {
    const response = await fetch('/email-test/status', {credentials:'same-origin', cache:'no-store'});
    if (!response.ok) throw Error('Não foi possível consultar a configuração SMTP.');
    const state = await response.json();
    if (state.provider !== 'Hostinger SMTP') throw Error('O servidor ainda usa a versão antiga. Reinicie o PDF Splitter.');
    if (state.sentCopyEnabled !== true || state.maxMessageBytes < 18 * 1024 * 1024)
      throw Error('Atualização de Enviados e anexos pendente. Reinicie o servidor e atualize a página.');
    if (state.sender !== C.sender.address || !['preview','test','live'].includes(state.mode) ||
        JSON.stringify(state.recipients) !== JSON.stringify(state.mode === 'test' ? C.delivery.to : []) ||
        JSON.stringify(state.cc) !== JSON.stringify(state.mode === 'test' ? [] : C.delivery.cc))
      throw Error('A configuração de remetente, destinatários ou cópias no servidor difere da prévia.');
    C.setDeliveryMode(state.mode);
    authState = state;
    const testing = state.mode === 'test', preview = state.mode === 'preview';
    $('sender-summary').textContent = C.sender.address + (preview ? ' · prévia, sem disparos' : testing ? ' · teste restrito' : ' · operação real');
    document.querySelector('.test-routing strong').textContent = preview ? 'Próximo mês · envio desativado' : testing ? 'Modo de teste · somente 2 destinatários' : 'Operação real · representantes';
    $('test-recipients').textContent = testing ? C.delivery.to.join(' · ') : 'Cc: ' + C.delivery.cc.join(' · ');
    document.querySelector('.test-routing small').textContent = preview ? 'A prévia mostra os destinatários reais; nenhum e-mail pode ser enviado neste modo.'
      : testing ? 'Representantes e endereços em Cc não receberão mensagens.' : 'Somente mensagens completas e revisadas serão enviadas.';
    // Login (e-mail + senha real) abre a sessão em qualquer modo; na prévia o envio continua impossível.
    const sessionReady = Boolean(state.setup?.originValid);
    $('auth-status').textContent = preview
      ? (state.sessionActive ? 'Conectado como ' + (state.operator || '') + ' · prévia, envio desativado.'
        : sessionReady ? 'Envio real desativado. Entre com a conta de e-mail para usar o assistente.'
        : 'Envio real desativado. Endereço HTTPS não configurado no servidor; o assistente fica bloqueado.')
      : state.connected ? 'Conectado como ' + (state.operator || '') + ' · ' + (testing ? 'teste restrito' : 'operação real')
        + (state.senderReady ? '' : ' · ATENÇÃO: senha de envio da conta ' + C.sender.address + ' não configurada no servidor')
      : sessionReady ? 'Pronto para entrar · informe a senha da caixa'
      : 'Endereço HTTPS não configurado no servidor.';
    $('auth-banner').dataset.state = (preview ? state.sessionActive : state.connected) ? 'ok' : sessionReady ? 'warn' : 'error';
    $('connect-smtp').textContent = preview ? 'Entrar (prévia)' : testing ? 'Entrar para testar' : 'Entrar para enviar';
    $('connect-smtp').disabled = preview ? !sessionReady || state.sessionActive : !sessionReady || state.connected;
    $('send-batch').textContent = testing ? 'Enviar revisados para teste' : 'Enviar revisados aos representantes';
    $('send-note').textContent = preview ? 'Envio desativado nesta prévia. Confira destinatários, cópias, valores e PDFs agora; a operação real será habilitada no próximo mês.'
      : testing ? 'O envio exige as quatro conferências, desbloqueio SMTP e confirmação explícita. Somente as duas contas de teste receberão.'
      : 'O envio exige as quatro conferências, desbloqueio SMTP e confirmação explícita. Representantes e Cc receberão a mensagem.';
    document.querySelector('.review-disclaimer').textContent = preview ? 'Nenhum disparo é possível no modo de prévia.'
      : 'Somente mensagens revisadas e sem pendências podem ser enviadas. Uma resposta de aceite SMTP não confirma a entrega.';
    document.querySelector('.review-panel th:nth-child(2)').textContent = testing ? 'Contato cadastrado · não recebe' : 'Destinatário do representante';
    document.querySelector('.sender-setting small').textContent = preview ? 'Envio desativado enquanto o lote é preparado.'
      : testing ? 'O envio fica limitado às duas contas de teste.' : 'As mensagens sairão desta conta para os representantes revisados.';
  } catch (error) {
    authState = {configured:false, connected:false, sessionActive:false, csrf:null};
    $('auth-status').textContent = error.message;
    $('auth-banner').dataset.state = 'error';
    $('connect-smtp').disabled = true;
  }
  render();
  updateChecks();
  document.dispatchEvent(new CustomEvent('auth-state'));
}
const loginDialog = $('login-dialog');
$('connect-smtp').onclick = () => { loginDialog.showModal(); ($('smtp-email').value ? $('smtp-password') : $('smtp-email')).focus(); };
// Ao fechar (Cancelar, ×, Esc ou login aceito) a senha some e volta a ficar oculta.
function resetLoginForm() {
  $('smtp-password').value = '';
  $('smtp-password').type = 'password';
  $('smtp-password-toggle').setAttribute('aria-label', 'Mostrar senha');
  $('smtp-password-toggle').setAttribute('aria-pressed', 'false');
}
$('smtp-unlock-cancel').onclick = () => { resetLoginForm(); loginDialog.close(); };
loginDialog.addEventListener('close', resetLoginForm);
$('smtp-password-toggle').onclick = () => {
  const toText = $('smtp-password').type === 'password';
  $('smtp-password').type = toText ? 'text' : 'password';
  $('smtp-password-toggle').setAttribute('aria-label', toText ? 'Ocultar senha' : 'Mostrar senha');
  $('smtp-password-toggle').setAttribute('aria-pressed', String(toText));
};
$('smtp-unlock').onsubmit = async event => {
  event.preventDefault();
  const email = $('smtp-email').value.trim().toLowerCase(), password = $('smtp-password').value;
  $('smtp-password').value = '';
  if (!email || !password) return;
  try {
    const response = await fetch('/email-test/login', {method:'POST', credentials:'same-origin',
      headers:{'Content-Type':'application/json'}, body:JSON.stringify({email, password})});
    const result = await response.json();
    if (!response.ok) throw Error(result.detail || 'Não foi possível entrar com essa conta.');
    try { localStorage.setItem('pdf-splitter.operator.v1', email); } catch {}
    loginDialog.close();
    await refreshAuthStatus();
  } catch (error) { tell(error.message, true); }
};
function resizePreviewEmail() {
  const frame = $('preview-body'), doc = frame.contentDocument;
  if (!doc?.body) return;
  frame.style.height = '1px';
  frame.style.height = Math.max(doc.body.scrollHeight, doc.documentElement.scrollHeight, 1) + 'px';
}
$('preview-body').addEventListener('load', resizePreviewEmail);
window.addEventListener('resize', resizePreviewEmail);
document.querySelectorAll('.filter').forEach(button => button.addEventListener('click',() => {
  activeFilter = button.dataset.filter;
  document.querySelectorAll('.filter').forEach(item => {
    const selected = item === button;
    item.classList.toggle('active', selected);
    item.setAttribute('aria-pressed', String(selected));
  });
  render();
}));
function showPreview(row) {
  if (issues(row).length) return tell('Esta mensagem está pendente. Corrija os dados ou PDFs antes de conferir.', true);
  const contact = contacts.get(row.code), msg = C.message(row,contact,settings());
  urls.forEach(u => URL.revokeObjectURL(u)); urls = [];
  previewCode = row.code;
  $('preview-title').textContent = contact.company;
  $('preview-subtitle').textContent = 'Código ' + row.code + ' · ' + (contact.person || row.person || 'Representante');
  $('preview-subject').textContent = msg.subject;
  $('preview-meta').replaceChildren();
  for (const [label, value] of [['De', msg.from], ['Para', msg.to.join('; ')], ['Cc', msg.cc.join('; ') || 'Sem cópias'], ['Assunto', msg.subject]]) {
    const entry = document.createElement('div'), name = document.createElement('strong'), content = document.createElement('span');
    entry.className = 'meta-row'; name.textContent = label; content.textContent = value;
    entry.append(name, content); $('preview-meta').append(entry);
  }
  const messageFiles = attachments.filter(a => a.code === row.code);
  // O e-mail enviado leva as logos embutidas (cid:); a prévia no navegador usa os mesmos arquivos do servidor.
  $('preview-body').srcdoc = C.htmlMessage(row,contact,settings(),messageFiles)
    .replace('cid:logo-header@empresa.exemplo.com.br', '/static/logo-header-m.png')
    .replace('cid:logo-footer@empresa.exemplo.com.br', '/static/logo-wordmark-footer.png');
  $('preview-files').replaceChildren();
  $('preview-file-count').textContent = '(' + messageFiles.length + ')';
  for (const file of messageFiles) {
    const li = document.createElement('li'), a = document.createElement('a');
    a.textContent = file.name + ' (' + file.pages + ' páginas) — abrir PDF';
    a.href = URL.createObjectURL(new Blob([file.bytes], {type:'application/pdf'})); urls.push(a.href);
    a.target = '_blank'; a.rel = 'noopener'; li.append(a); $('preview-files').append(li);
  }
  document.querySelectorAll('.review-check').forEach(box => { box.checked = false; box.closest('.check').classList.remove('done'); });
  updateChecks();
  const available = monthly.filter(item => !issues(item).length), index = available.findIndex(item => item.code === row.code);
  $('preview-position').textContent = 'Mensagem ' + (index + 1) + ' de ' + available.length;
  $('preview-previous').disabled = index <= 0;
  $('preview-next').disabled = index >= available.length - 1;
  if (!$('preview').open) $('preview').showModal();
  requestAnimationFrame(resizePreviewEmail);
}
function updateChecks() {
  const boxes = [...document.querySelectorAll('.review-check')], count = boxes.filter(box => box.checked).length;
  $('check-progress-fill').style.width = count / boxes.length * 100 + '%';
  $('review').disabled = count !== boxes.length || busy;
  $('review').textContent = count === boxes.length ? 'Marcar mensagem como revisada' : 'Faltam ' + (boxes.length - count) + ' conferências';
  $('send-individual').disabled = count !== boxes.length || !authState.sendEnabled || !authState.connected || busy || sentCodes.has(previewCode);
}
document.querySelectorAll('.review-check').forEach(box => box.addEventListener('change', () => {box.closest('.check').classList.toggle('done',box.checked); updateChecks();}));
for (const [id, offset] of [['preview-previous',-1],['preview-next',1]]) $(id).onclick = () => {
  const available = monthly.filter(item => !issues(item).length);
  const index = available.findIndex(item => item.code === previewCode);
  if (available[index + offset]) showPreview(available[index + offset]);
};
$('review').onclick = () => {
  if ([...document.querySelectorAll('.review-check')].some(box => !box.checked)) return tell('Conclua as quatro conferências da mensagem.',true);
  const row = monthly.find(r => r.code === previewCode);
  if (!row || issues(row).length) return tell('A mensagem possui pendências.',true);
  reviewed.add(row.code); $('preview').close(); render();
};
function pdfBase64(bytes) {
  let binary = '';
  for (let index = 0; index < bytes.length; index += 16384)
    binary += String.fromCharCode(...bytes.subarray(index, index + 16384));
  return btoa(binary);
}
const sendProgressItems = new Map();
function beginSendProgress(rows, testing) {
  const dialog = $('send-progress'), list = $('send-progress-list');
  sendProgressItems.clear(); list.replaceChildren();
  $('send-progress-title').textContent = 'Enviando relatórios';
  $('send-progress-current').textContent = 'Preparando o primeiro e-mail…';
  $('send-progress-close').disabled = true;
  for (const row of rows) {
    const item = document.createElement('li'); item.className = 'send-progress-item'; item.dataset.state = 'queued';
    const info = document.createElement('div'); info.className = 'send-progress-info';
    const name = document.createElement('strong'); name.textContent = row.company;
    const recipient = document.createElement('small');
    recipient.textContent = 'Código ' + row.code + ' · Para: ' + (testing ? C.delivery.to.join('; ') : contacts.get(row.code).emails.join('; '));
    info.append(name, recipient);
    const state = document.createElement('span'); state.className = 'send-progress-state'; state.textContent = 'Na fila';
    item.append(info, state); list.append(item);
    sendProgressItems.set(row.code, {item, state});
  }
  refreshSendProgress(rows.length, 0, 0, 0, 0);
  dialog.showModal();
}
function setSendProgressItem(code, kind, label) {
  const entry = sendProgressItems.get(code);
  if (!entry) return;
  entry.item.dataset.state = kind;
  entry.state.textContent = label;
  if (kind === 'sending') entry.item.scrollIntoView({block:'nearest', behavior:'smooth'});
}
function refreshSendProgress(total, processed, accepted, skipped, failed) {
  const track = $('send-progress-track');
  track.setAttribute('aria-valuemax', String(total));
  track.setAttribute('aria-valuenow', String(processed));
  $('send-progress-fill').style.width = (total ? processed / total * 100 : 0) + '%';
  $('send-progress-count').textContent = processed + ' de ' + total + ' processadas';
  $('send-count-accepted').textContent = accepted;
  $('send-count-skipped').textContent = skipped;
  $('send-count-failed').textContent = failed;
}
$('send-progress').addEventListener('cancel', event => { if (busy) event.preventDefault(); });
$('send-progress-close').onclick = () => $('send-progress').close();
// Resultado: {ran:false, reason} quando nada chegou a ser enviado (busy, locked, invalid, cancelled,
// confirmation); {ran:true, accepted, skipped, failed, interrupted, copyWarnings} quando o lote foi tentado.
async function sendSelected(rows) {
  const notRun = (reason, message, error = true) => { tell(message, error); return {ran:false, reason}; };
  if (busy) return notRun('busy', 'Aguarde a operação em andamento terminar.');
  if (!authState.sendEnabled || !authState.connected || !authState.csrf) return notRun('locked', 'O envio está desativado ou o SMTP ainda não foi desbloqueado.');
  if (!rows.length || rows.some(row => issues(row).length || !reviewed.has(row.code) || sentCodes.has(row.code)))
    return notRun('invalid', 'Envie somente mensagens revisadas, completas e ainda não aceitas pelo provedor.');
  const testing = authState.mode === 'test';
  const description = testing ? 'somente para ' + C.delivery.to.join(' e ') + '?\n\nNenhum representante nem endereço em Cc receberá.'
    : 'aos representantes revisados, com cópia para ' + C.delivery.cc.join(' e ') + '?';
  if (!window.confirm('Enviar ' + rows.length + (rows.length === 1 ? ' mensagem' : ' mensagens') +
      ' da conta ' + C.sender.address + ' ' + description)) return notRun('cancelled', 'Envio cancelado. Nenhum e-mail foi enviado.', false);
  // Normaliza maiúsculas/minúsculas e espaços nas pontas: o operador não precisa acertar
  // byte a byte, só deixar claro que quer mesmo enviar para os representantes reais.
  const typedConfirmation = testing ? '' : (window.prompt('Para confirmar o envio real, digite ENVIAR ' + rows.length + ':') || '').trim().toUpperCase();
  if (!testing && typedConfirmation !== ('ENVIAR ' + rows.length))
    return notRun('confirmation', 'Confirmação incorreta. Nenhum e-mail foi enviado.');
  busy = true; render(); updateChecks();
  const accepted = [], skipped = [], copyWarnings = [];
  let failed = null, interrupted = null, processed = 0, currentRow = null;
  beginSendProgress(rows, testing);
  try {
    for (const [index, row] of rows.entries()) {
      currentRow = row;
      setSendProgressItem(row.code, 'sending', 'Enviando…');
      $('send-progress-current').textContent = 'Mensagem ' + (index + 1) + ' de ' + rows.length + ' · ' + row.company;
      tell('Enviando mensagem ' + (index + 1) + ' de ' + rows.length + ' · código ' + row.code + '.');
      const files = attachments.filter(file => file.code === row.code);
      const msg = C.message(row, contacts.get(row.code), settings());
      const message = {code:row.code, reviewed:true, subject:msg.subject, to:msg.to, cc:msg.cc,
        html:C.htmlMessage(row, contacts.get(row.code), settings(), files),
        attachments:files.map(file => ({name:file.name, data:pdfBase64(file.bytes)}))};
      const response = await fetch('/email-test/send', {method:'POST', credentials:'same-origin',
        headers:{'Content-Type':'application/json', 'X-CSRF-Token':authState.csrf},
        body:JSON.stringify({confirmation:testing ? 'ENVIAR TESTE PARA 2 CONTAS' : 'ENVIAR REPRESENTANTES', messages:[message]})});
      const result = await response.json();
      if (!response.ok) throw Error('Código ' + row.code + ': ' + (result.detail || 'O servidor recusou o envio.'));
      for (const code of result.accepted) { sentCodes.add(code); accepted.push(code); }
      for (const item of result.skipped) { sentCodes.add(item.code); skipped.push(item.code); }
      copyWarnings.push(...(result.sentCopyWarnings || []));
      processed++;
      if (result.failed?.length) {
        failed = result.failed[0];
        setSendProgressItem(row.code, 'uncertain', accepted.includes(row.code) ? 'Aceito · conferir histórico' : 'Falha · conferir histórico');
      } else if (copyWarnings.includes(row.code)) setSendProgressItem(row.code, 'warning', 'Aceito · cópia não salva');
      else if (accepted.includes(row.code)) setSendProgressItem(row.code, 'accepted', 'Aceito pelo SMTP');
      else if (skipped.includes(row.code)) setSendProgressItem(row.code, 'skipped', 'Já registrado');
      else throw Error('Código ' + row.code + ': resposta sem resultado. Confira o histórico.');
      refreshSendProgress(rows.length, processed, accepted.length, skipped.length, Number(Boolean(failed)));
      if (failed) break;
      currentRow = null;
    }
  } catch (error) {
    interrupted = error.message || 'Falha ao enviar a mensagem.';
    if (currentRow) {
      setSendProgressItem(currentRow.code, 'uncertain', 'Resultado incerto · conferir histórico');
      processed++;
    }
  }
  finally {
    if (failed || interrupted) {
      for (const row of rows) if (sendProgressItems.get(row.code)?.item.dataset.state === 'queued')
        setSendProgressItem(row.code, 'queued', 'Não iniciado');
    }
    refreshSendProgress(rows.length, processed, accepted.length, skipped.length, Number(Boolean(failed || interrupted)));
    $('send-progress-title').textContent = failed || interrupted ? 'Envio interrompido' : 'Envio concluído';
    $('send-progress-current').textContent = failed ? 'Interrompido no código ' + failed.code + ': ' + failed.error
      : interrupted || (copyWarnings.length ? 'Envio concluído com aviso sobre a cópia em Enviados.' : 'Todas as mensagens foram processadas.');
    $('send-progress-close').disabled = false;
    const detail = accepted.length + ' de ' + rows.length + ' mensagem(ns) aceita(s) pelo SMTP; '
      + skipped.length + ' já registrada(s) anteriormente.'
      + (copyWarnings.length ? ' Cópia em Enviados não salva para o(s) código(s) ' + copyWarnings.join(', ') + '. Não reenvie essas mensagens.' : '')
      + (failed ? ' Interrompido no código ' + failed.code + ': ' + failed.error : '')
      + (interrupted ? ' Interrompido: ' + interrupted : '');
    tell(detail, Boolean(failed || interrupted || copyWarnings.length));
    if (accepted.length || skipped.length) $('preview').close();
    busy = false; render(); updateChecks();
  }
  return {ran:true, codes:rows.map(row => row.code), accepted, skipped, failed, interrupted, copyWarnings};
}
$('send-individual').onclick = () => {
  if ([...document.querySelectorAll('.review-check')].some(box => !box.checked)) return;
  const row = monthly.find(item => item.code === previewCode);
  if (!row) return;
  reviewed.add(row.code);
  sendSelected([row]);
};
$('review-all').onclick = () => {
  const ready = monthly.filter(row => !issues(row).length && !reviewed.has(row.code));
  if (!ready.length) return tell('Não há mensagens prontas para aprovar.', true);
  if (!window.confirm('Aprovar de uma vez ' + ready.length + (ready.length === 1 ? ' mensagem' : ' mensagens') + '?')) return;
  ready.forEach(row => reviewed.add(row.code));
  render();
};
$('send-batch').onclick = () => sendSelected(monthly.filter(row => reviewed.has(row.code) && !sentCodes.has(row.code) && !issues(row).length));
$('confirm').onclick = () => {
  const rows = monthly.filter(r => reviewed.has(r.code));
  if (!rows.length || rows.length !== reviewed.size || rows.some(r => issues(r).length))
    return tell('Há mensagens revisadas que agora estão pendentes. Corrija e confira novamente antes de confirmar.',true);
  const s = settings();
  if (!window.confirm('Registrar a revisão de ' + rows.length + ' mensagens do relatório ' + s.report + ', referência ' + s.reference + '?\n\nNenhum e-mail será enviado.')) return;
  try {
    const history = restore(HISTORY_KEY, []);
    history.push({at:new Date().toISOString(), report:s.report, reference:s.reference, sender:C.sender.address, count:rows.length, status:'reviewed_not_sent',
      items:rows.map(r => ({code:r.code, ...C.message(r,contacts.get(r.code),s), attachments:attachments.filter(a => a.code === r.code).map(a => ({name:a.name, sha256:a.hash}))}))});
    localStorage.setItem(HISTORY_KEY,JSON.stringify(history.slice(-30)));
    reviewed.clear(); render(); tell('Revisão registrada. Nenhum e-mail foi enviado. O envio depende do desbloqueio SMTP.');
  } catch { tell('Não foi possível salvar o histórico local. Verifique o espaço ou as permissões do navegador.',true); }
};
for (const id of ['report','reference','cc','signature']) $(id).addEventListener('input', () => {invalidate(); render();});
$('load-contact').onclick = () => {
  try {
    const id = C.code($('contact-code').value), contact = contacts.get(id);
    if (!contact) {
      const row = monthly.find(r => r.code === id);
      for (const field of ['company','person','cnpj']) $('contact-' + field).value = row ? row[field] : '';
      $('contact-emails').value = ''; $('contact-greeting').value = '';
      return tell('Código ainda não cadastrado. Preencha o e-mail e salve.');
    }
    for (const field of ['company','person','cnpj','greeting']) $('contact-' + field).value = contact[field] || '';
    $('contact-emails').value = contact.emails.join('; ');
  } catch(e) { tell(e.message,true); }
};
$('contact-form').onsubmit = e => {
  e.preventDefault();
  try {
    const item = {code:C.code($('contact-code').value), company:$('contact-company').value.trim(), person:$('contact-person').value.trim(), cnpj:C.digits($('contact-cnpj').value), emails:C.emails($('contact-emails').value), greeting:$('contact-greeting').value.trim()};
    if (!item.company || !item.person || item.cnpj.length !== 14) throw Error('Preencha empresa, responsável e CNPJ com 14 dígitos.');
    const next = new Map(contacts); next.set(item.code,item); saveContacts(next); invalidate(); render(); tell('Cadastro salvo neste navegador.');
  } catch(e) { tell(e.message,true); }
};
function showFileProgress(title, detail, current, total) {
  const panel = $('file-progress'), track = $('file-progress-track');
  panel.hidden = false;
  panel.dataset.state = 'busy';
  $('file-progress-title').textContent = title;
  $('file-progress-detail').textContent = detail;
  $('file-progress-close').hidden = true;
  const determinate = Number.isFinite(total) && total > 0;
  track.classList.toggle('determinate', determinate);
  if (determinate) {
    const percent = Math.max(0, Math.min(100, Math.round(current / total * 100)));
    $('file-progress-fill').style.width = percent + '%';
    track.setAttribute('aria-valuenow', String(percent));
    track.setAttribute('aria-valuemin', '0');
    track.setAttribute('aria-valuemax', '100');
  } else {
    $('file-progress-fill').style.width = '';
    track.removeAttribute('aria-valuenow');
    track.removeAttribute('aria-valuemin');
    track.removeAttribute('aria-valuemax');
  }
}
function finishFileProgress(state, detail) {
  const panel = $('file-progress');
  panel.dataset.state = state;
  $('file-progress-title').textContent = state === 'done' ? 'Leitura concluída' : 'Não foi possível concluir';
  $('file-progress-detail').textContent = detail;
  $('file-progress-track').classList.add('determinate');
  $('file-progress-fill').style.width = state === 'done' ? '100%' : '0%';
  $('file-progress-track').setAttribute('aria-valuenow', state === 'done' ? '100' : '0');
  $('file-progress-track').setAttribute('aria-valuemin', '0');
  $('file-progress-track').setAttribute('aria-valuemax', '100');
  $('file-progress-close').hidden = false;
}
$('file-progress-close').onclick = () => { $('file-progress').hidden = true; };
const allowPaint = () => new Promise(resolve => setTimeout(resolve, 0));
async function operation(fn, label) {
  if (busy) return;
  busy = true;
  const controls = [...document.querySelectorAll('input,textarea,button')], old = controls.map(el => el.disabled);
  controls.forEach(el => el.disabled = true);
  showFileProgress('Iniciando leitura', label);
  tell('Lendo e validando arquivos…');
  try {
    await allowPaint();
    const result = await fn();
    if (result === false) $('file-progress').hidden = true;
    else finishFileProgress('done', $('status').textContent);
  } catch(e) {
    const message = e.message || 'Não foi possível ler o arquivo.';
    tell(message,true);
    finishFileProgress('error', message);
  }
  finally { busy = false; controls.forEach((el,i) => el.disabled = old[i]); render(); }
}
function xml(text) {
  const doc = new DOMParser().parseFromString(text,'application/xml');
  if (doc.querySelector('parsererror')) throw Error('Planilha contém XML inválido.');
  return doc;
}
async function readXlsx(file) {
  if (!file || !/\.xlsx$/i.test(file.name)) throw Error('Selecione um arquivo .xlsx.');
  if (file.size > 15e6) throw Error('Planilha acima de 15 MB.');
  const zip = await JSZip.loadAsync(file), names = Object.keys(zip.files);
  if (names.length > 2000) throw Error('Planilha com estrutura excessivamente grande.');
  let size = 0;
  async function part(path) {
    const entry = zip.file(path);
    if (!entry) throw Error('Arquivo Excel incompleto: ' + path);
    const text = await entry.async('string'); size += text.length;
    if (size > 30e6) throw Error('Planilha descompactada acima de 30 MB.');
    return xml(text);
  }
  const strings = zip.file('xl/sharedStrings.xml') ? [...(await part('xl/sharedStrings.xml')).getElementsByTagName('si')].map(el => [...el.getElementsByTagName('t')].map(t => t.textContent).join('')) : [];
  const wb = await part('xl/workbook.xml'), rels = await part('xl/_rels/workbook.xml.rels');
  const links = new Map([...rels.getElementsByTagName('Relationship')].filter(r => r.getAttribute('TargetMode') !== 'External').map(r => [r.getAttribute('Id'),r.getAttribute('Target')]));
  const sheets = [];
  for (const sheet of wb.getElementsByTagName('sheet')) {
    const target = links.get(sheet.getAttribute('r:id'));
    if (!target) continue;
    const path = target.startsWith('/') ? target.slice(1) : 'xl/' + target.replace(/^\.\//,'');
    const doc = await part(path), rows = [];
    for (const row of doc.getElementsByTagName('row')) {
      const values = [];
      for (const cell of row.getElementsByTagName('c')) {
        const ref = cell.getAttribute('r') || '';
        const col = (ref.match(/^[A-Z]+/) || [''])[0];
        if (!col) throw Error('Célula sem endereço na planilha.');
        let index = 0; for (const char of col) index = index * 26 + char.charCodeAt(0) - 64;
        if (index > 200) throw Error('Planilha com mais de 200 colunas.');
        const type = cell.getAttribute('t'), v = cell.getElementsByTagName('v')[0];
        let value = v ? v.textContent : null;
        if (type === 's') value = strings[Number(value)];
        else if (type === 'inlineStr') value = [...cell.getElementsByTagName('t')].map(t => t.textContent).join('');
        else if (type === 'e' || (!v && cell.getElementsByTagName('f').length)) value = NaN;
        else if (value !== null && type !== 'str') value = Number(value);
        values[index - 1] = value;
      }
      rows.push(Array.from(values, v => v === undefined ? null : v));
      if (rows.length > 10000) throw Error('Planilha com mais de 10.000 linhas.');
    }
    sheets.push({name:sheet.getAttribute('name'), rows});
  }
  return sheets;
}
// options.replace: a planilha passa a ser a única fonte (fluxo do assistente); sem ele, mescla com o cadastro local.
// options.confirm(changed, dropped): quando informado, substitui o window.confirm nativo por uma tela própria do chamador.
async function processContactsFile(file, options = {}) {
  showFileProgress('Lendo base de clientes', file?.name || 'Planilha de contatos');
  const items = C.contacts(await readXlsx(file));
  showFileProgress('Validando destinatários', items.length + ' cadastros encontrados.');
  const replace = options.replace === true;
  const next = replace ? new Map() : new Map(contacts);
  const changed = items.filter(item => contacts.has(item.code) && JSON.stringify(contacts.get(item.code)) !== JSON.stringify(item));
  const incoming = new Set(items.map(item => item.code));
  const dropped = replace ? [...contacts.keys()].filter(code => !incoming.has(code)) : [];
  if (changed.length || dropped.length) {
    const confirmed = options.confirm ? await options.confirm(changed, dropped) : window.confirm(!replace
      ? 'Atualizar ' + changed.length + ' cadastros existentes com os dados desta planilha? Confira os destinatários novamente após importar.'
      : 'A base mestre substituirá o cadastro salvo neste navegador.'
        + (changed.length ? '\n\nAtualizar ' + changed.length + ' cadastro(s) existente(s): códigos ' + changed.map(item => item.code).join(', ') + '.' : '')
        + (dropped.length ? '\n\nRemover ' + dropped.length + ' cadastro(s) que não constam na base mestre: códigos ' + dropped.join(', ') + '.' : '')
        + '\n\nContinuar?');
    if (!confirmed) { tell('Importação da base cancelada. Nenhum cadastro foi alterado.'); return false; }
  }
  items.forEach(item => next.set(item.code,item)); saveContacts(next); invalidate(); tell(items.length + ' cadastros importados.'); $('contacts-file').value = '';
}
$('contacts-file').onchange = e => operation(() => processContactsFile(e.target.files[0]), 'Preparando base de clientes…');
$('monthly-file').onchange = e => operation(async () => {
  // Descarta o lote anterior mesmo se a nova importação falhar.
  invalidate(); monthly = []; attachments = []; $('attachments-file').value = '';
  $('monthly-summary').textContent = ''; $('attachments-summary').textContent = '';
  $('package-summary').textContent = '';
  $('batch-name').textContent = 'Arquivos separados';
  $('batch-period').textContent = 'Informe os meses nos ajustes do lote';
  const file = e.target.files[0];
  showFileProgress('Lendo planilha mensal', file?.name || 'Planilha de comissões');
  monthly = C.commissions(await readXlsx(file));
  showFileProgress('Validando valores', monthly.length + ' representantes encontrados.');
  e.target.value = '';
  $('monthly-summary').textContent = file.name + ' — ' + monthly.length + ' representantes. Valores conferidos em centavos.';
  tell('Planilha mensal importada. Informe os meses e selecione os PDFs deste lote.');
}, 'Preparando planilha de comissões…');
async function readAttachments(source) {
  const pending = [], names = new Set(), jobs = []; let total = 0;
  async function add(name, bytes) {
    const match = /^(\d+)\s*-\s*.+\.pdf$/i.exec(name);
    if (!match) throw Error('PDF sem código no início do nome: ' + name);
    if (names.has(name)) throw Error('Nome de PDF duplicado: ' + name);
    names.add(name); total += bytes.length;
    if (total > 200e6 || bytes.length > 30e6 || pending.length >= 300) throw Error('Limite: 300 PDFs, 30 MB por PDF e 200 MB por lote.');
    const pdf = await PDFLib.PDFDocument.load(bytes);
    if (!pdf.getPageCount()) throw Error('PDF sem páginas: ' + name);
    const hash = await C.sha256(bytes);
    if (pending.some(a => a.hash === hash)) throw Error('Mesmo PDF repetido com outro nome: ' + name);
    pending.push({name, code:C.code(match[1]), bytes, pages:pdf.getPageCount(), hash});
  }
  for (const file of source) {
    if (file.size > 200e6) throw Error('Arquivo acima de 200 MB.');
    if (/\.zip$/i.test(file.name)) {
      showFileProgress('Abrindo ZIP', file.name);
      await allowPaint();
      const zip = await JSZip.loadAsync(file), entries = Object.values(zip.files).filter(f => !f.dir && /\.pdf$/i.test(f.name));
      if (!entries.length || entries.length > 300) throw Error('O ZIP deve conter de 1 a 300 PDFs.');
      for (const entry of entries) jobs.push({name:entry.name.split('/').pop(), read:() => entry.async('uint8array')});
    } else if (/\.pdf$/i.test(file.name)) jobs.push({name:file.name, read:async () => new Uint8Array(await file.arrayBuffer())});
    else throw Error('Selecione somente PDFs ou ZIP.');
  }
  if (jobs.length > 300) throw Error('Limite: 300 PDFs por lote.');
  for (let i = 0; i < jobs.length; i++) {
    showFileProgress('Validando PDFs', (i + 1) + ' de ' + jobs.length + ': ' + jobs[i].name, i, jobs.length);
    if (i % 4 === 0) await allowPaint();
    await add(jobs[i].name, await jobs[i].read());
    showFileProgress('Validando PDFs', (i + 1) + ' de ' + jobs.length + ' conferidos', i + 1, jobs.length);
  }
  return pending;
}
$('attachments-file').onchange = e => operation(async () => {
  invalidate(); attachments = []; $('attachments-summary').textContent = '';
  if (!monthly.length) throw Error('Importe primeiro a planilha mensal.');
  showFileProgress('Lendo anexos', e.target.files.length + ' arquivo(s) selecionado(s).');
  attachments = await readAttachments([...e.target.files]);
  $('attachments-summary').textContent = attachments.length + ' PDFs carregados para conferência.';
  tell('Anexos associados pelo código. Abra cada PDF na prévia para conferir conteúdo e período.');
}, 'Preparando anexos…');
function uploadPackage(form, fileName) {
  return new Promise((resolve, reject) => {
    const request = new XMLHttpRequest();
    request.open('POST', '/preparar-pacote');
    request.responseType = 'blob';
    request.upload.onprogress = event => {
      const measurable = event.lengthComputable && event.total > 0;
      showFileProgress('Enviando pacote', fileName + (measurable ? ' · ' + Math.round(event.loaded / event.total * 100) + '%' : ''),
        measurable ? event.loaded : undefined, measurable ? event.total : undefined);
    };
    request.upload.onload = () => showFileProgress('Preparando relatórios', 'O servidor está extraindo os PDFs e conferindo a planilha.');
    request.onerror = () => reject(Error('Falha de conexão ao enviar o pacote. Tente novamente.'));
    request.onabort = () => reject(Error('Envio do pacote interrompido.'));
    request.onload = async () => {
      if (request.status >= 200 && request.status < 300) return resolve(request.response);
      let detail = 'Não foi possível preparar o RAR.';
      try { detail = JSON.parse(await request.response.text()).detail || detail; } catch {}
      reject(Error(detail));
    };
    showFileProgress('Enviando pacote', fileName);
    request.send(form);
  });
}
// prefetchedResponse: ZIP já preparado pelo servidor (fluxo do assistente); sem ele, envia o RAR.
async function processPackageFile(file, prefetchedResponse) {
  if (!file) return false;
  if (!/^\d{2}\.\d{4}\.rar$/i.test(file.name)) throw Error('Selecione o RAR mensal com nome MM.AAAA.rar, por exemplo 09.2026.rar.');
  if (file.size > 100e6) throw Error('RAR acima do limite de 100 MB.');
  let response = prefetchedResponse;
  if (!response) {
    const form = new FormData(); form.append('arquivo', file);
    response = await uploadPackage(form, file.name);
  }
  showFileProgress('Lendo pacote preparado', 'Abrindo os arquivos devolvidos pelo servidor.');
  await allowPaint();
  const prepared = await JSZip.loadAsync(response);
  const manifestEntry = prepared.file('manifest.json'), sheetEntry = prepared.file('planilha.xlsx');
  if (!manifestEntry || !sheetEntry) throw Error('O pacote preparado está incompleto.');
  const manifest = JSON.parse(await manifestEntry.async('string'));
  if (!Array.isArray(manifest.attachments) || !manifest.attachments.length || manifest.attachments.length > 300) throw Error('Número de PDFs inválido no pacote.');
  showFileProgress('Validando planilha', manifest.sheetName || 'Planilha mensal');
  await allowPaint();
  const sheetBytes = await sheetEntry.async('uint8array');
  const sheet = new File([sheetBytes], manifest.sheetName || 'planilha.xlsx', {type:'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'});
  const nextMonthly = C.commissions(await readXlsx(sheet));
  const source = [];
  for (let i = 0; i < manifest.attachments.length; i++) {
    const item = manifest.attachments[i];
    showFileProgress('Abrindo PDFs', (i + 1) + ' de ' + manifest.attachments.length + ': ' + item.name, i, manifest.attachments.length);
    if (i % 4 === 0) await allowPaint();
    const entry = prepared.file('pdfs/' + item.name);
    if (!entry) throw Error('Falta o PDF ' + item.name + ' no pacote preparado.');
    source.push(new File([await entry.async('uint8array')], item.name, {type:'application/pdf'}));
  }
  const nextAttachments = await readAttachments(source);
  // Ordens de Repasse / Recibos de Adiantamento: save-only, carried through as-is (no
  // splitting, no preview, never attached to an e-mail).
  const passthrough = manifest.passthrough || [];
  const nextPassthrough = [];
  for (let i = 0; i < passthrough.length; i++) {
    const item = passthrough[i];
    showFileProgress('Abrindo anexos para salvar', (i + 1) + ' de ' + passthrough.length + ': ' + item.name, i, passthrough.length);
    if (i % 4 === 0) await allowPaint();
    const entry = prepared.file(item.zipPath);
    if (!entry) throw Error('Falta o arquivo ' + item.name + ' no pacote preparado.');
    nextPassthrough.push({name:item.name, category:item.category, bytes:await entry.async('uint8array')});
  }
  showFileProgress('Associando destinatários', nextMonthly.length + ' representantes encontrados.');
  await allowPaint();
  const mismatches = C.orderEmailMismatches(nextMonthly, contacts, manifest.orderContacts || []);
  invalidate(); monthly = nextMonthly; attachments = nextAttachments;
  passthroughFiles = nextPassthrough;
  monthlySheetFile = {name: manifest.sheetName || 'planilha.xlsx', bytes: sheetBytes};
  $('reference').value = manifest.reference;
  $('report').value = manifest.report;
  $('batch-name').textContent = file.name;
  $('batch-period').textContent = 'Ref. ' + manifest.reference.slice(5) + '/' + manifest.reference.slice(0,4) + ' · relatório ' + manifest.report.slice(5) + '/' + manifest.report.slice(0,4);
  $('monthly-summary').textContent = manifest.sheetName + ' — ' + monthly.length + ' representantes.';
  $('attachments-summary').textContent = attachments.length + ' PDFs carregados para conferência.';
  $('package-summary').textContent = file.name + ' — ' + manifest.sources.length + ' relatórios de origem, ' + attachments.length + ' PDFs individuais, '
    + passthroughFiles.length + ' ordens/recibos para salvar.' + (mismatches.length ? ' Atenção: ' + mismatches.length + ' e-mails diferem do cadastro salvo; confira antes de revisar.' : '');
  manifestInfo = {reference: manifest.reference, report: manifest.report, sources: manifest.sources, attachments: manifest.attachments};
  $('package-file').value = '';
  tell('Pacote preparado. Confira os destinatários, valores e todos os PDFs antes de confirmar o lote.');
}
$('package-file').onchange = e => operation(() => processPackageFile(e.target.files[0]), 'Preparando pacote mensal…');
window.addEventListener('storage', e => {
  if (e.key === CONTACTS_KEY) {
    invalidate(); contacts.clear();
    try { for (const item of restore(CONTACTS_KEY,[])) contacts.set(C.code(item.code),item); } catch { contacts.clear(); }
    render(); tell('O cadastro mudou em outra aba. Confira novamente os destinatários.',true);
  }
});
render();
refreshAuthStatus();

