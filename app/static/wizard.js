/* Assistente do mês: caixa de e-mail → pacote → faturamento → recebimento → IA → salvar → envio.
   O operador confirma o arquivo e o pacote; daí em diante as etapas 3 a 6 rodam em sequência e só
   param para pedir uma decisão quando algo dá errado. O envio (etapa 7) sempre espera aprovação.
   Reaproveita o estado e as funções de email.js. */
'use strict';
(() => {
  const TOTAL_STEPS = 7;
  const STEP_LABELS = ['Verificar caixa de e-mail', 'Confirmar pacote', 'Desmembrar Faturamento',
    'Desmembrar Recebimento', 'Conferir valores e PDFs', 'Salvar PDFs no servidor', 'Aprovar e enviar e-mails'];
  const CATEGORIES = new Set(['faturamento', 'recebimento']);
  const XLSX_TYPE = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet';
  const panel = $('wizard-panel');
  const dialog = $('wizard-dialog');
  const tableSlot = $('wizard-table-slot');
  const reviewPanel = document.querySelector('.review-panel');
  const reviewPanelHome = {parent: reviewPanel.parentNode, next: reviewPanel.nextSibling};

  // A lista de passos é fixa; só o estado (feito/atual/pendente) muda a cada tela.
  const stepsList = $('wizard-steps-list');
  const stepItems = STEP_LABELS.map((label, index) => {
    const li = element('li');
    const dotEl = element('span', 'dot');
    li.append(dotEl, element('span', '', label));
    stepsList.append(li);
    return {li, dotEl, number: index + 1};
  });
  function renderSteps(current) {
    for (const {li, dotEl, number} of stepItems) {
      const state = number < current ? 'done' : number === current ? 'current' : 'pending';
      li.dataset.state = state;
      dotEl.textContent = state === 'done' ? '✓' : String(number);
    }
  }

  // A tabela de aprovação só mora dentro do assistente enquanto o passo 5 estiver em tela;
  // o resto do tempo ela volta para o lugar de sempre, para a importação manual continuar funcionando.
  // "Registrar revisão"/"Enviar revisados" somem dentro do assistente: eles enviariam sem passar
  // pelo card do assistente, que é quem conclui o mês ao final do envio.
  function placeTable(inWizard) {
    if (inWizard) tableSlot.appendChild(reviewPanel);
    else reviewPanelHome.parent.insertBefore(reviewPanel, reviewPanelHome.next);
    dialog.classList.toggle('has-table', inWizard);
    $('confirm').hidden = inWizard;
    $('send-batch').hidden = inWizard;
  }
  // O assistente abre na própria página, no lugar do cartão de apresentação (sem popup).
  const isOpen = () => !dialog.hidden;
  const tableStage = () => stage === 'approval' || stage === 'send-warning';
  function setOpen(open) {
    dialog.hidden = !open;
    $('wizard-trigger').hidden = open;
    placeTable(open && tableStage());
    if (open) dialog.scrollIntoView({behavior:'smooth', block:'start'});
  }
  $('open-wizard').onclick = () => setOpen(true);
  $('close-wizard').onclick = () => setOpen(false);
  // candidate: resposta de verificar-caixa; blob/manifest: pacote preparado baixado uma única vez.
  // notes: resumo do que as etapas automáticas fizeram, mostrado no cartão de aprovação.
  const emptyFlow = () => ({candidate:null, blob:null, manifest:null, loaded:null, notes:[]});
  let flow = emptyFlow();
  let working = false, gateButton = null, stage = 'start';

  const monthLabel = value => value.slice(5) + '/' + value.slice(0, 4);
  const plural = (count, one, many) => count + ' ' + (count === 1 ? one : many);
  const UNLOCK_WIZARD = 'Entre com a conta de e-mail (botão “Entrar” no aviso da conta, no topo da página) antes de usar o assistente.';
  const UNLOCK_SEND = 'Entre com a conta de e-mail antes de continuar.';
  const canSend = () => Boolean(authState.sendEnabled && authState.connected && authState.csrf);

  // Toda rota /wizard/* exige a sessão do operador e o token CSRF dela.
  async function api(url, options = {}) {
    if (!authState.csrf) throw Error(UNLOCK_WIZARD);
    const headers = {...(options.headers || {}), 'X-CSRF-Token':authState.csrf};
    const response = await fetch(url, {credentials:'same-origin', cache:'no-store', ...options, headers});
    if (!response.ok) {
      let detail = 'O servidor recusou a solicitação (' + response.status + ').';
      try { detail = (await response.json()).detail || detail; } catch {}
      throw Error(detail);
    }
    return response;
  }
  const postJson = (url, body) => api(url, {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)});

  // Usa operation() de email.js para ter o mesmo aviso de andamento e bloqueio de controles.
  async function withProgress(fn, label) {
    const outcome = {ran:false};
    await operation(async () => {
      outcome.ran = true;
      try { outcome.value = await fn(); return outcome.value; }
      catch (error) { outcome.error = error; throw error; }
    }, label);
    if (!outcome.ran) outcome.error = Error('Aguarde a operação em andamento terminar.');
    return outcome;
  }

  function element(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  // Desenha um único cartão: texto, fatos opcionais e no máximo uma ação principal e duas secundárias.
  function show({step, title, lines = [], facts = [], primary = null, secondary = null, tertiary = null, tone = '', name = ''}) {
    gateButton = null;
    stage = name;
    panel.dataset.tone = tone;
    renderSteps(step);
    if (isOpen()) placeTable(tableStage());
    const heading = element('div', 'panel-heading wizard-card-heading');
    heading.append(element('h2', '', title));
    const body = element('div', 'panel-body wizard-body');
    for (const line of lines) body.append(element('p', 'wizard-line', line));
    if (facts.length) {
      const list = element('ul', 'wizard-facts');
      for (const fact of facts) list.append(element('li', '', fact));
      body.append(list);
    }
    const actions = element('div', 'wizard-actions');
    for (const [spec, secondaryStyle] of [[primary, false], [secondary, true], [tertiary, true]]) {
      if (!spec) continue;
      const button = element('button', secondaryStyle ? 'button-secondary' : '', spec.label);
      button.type = 'button';
      // direct: usado só por telas de confirmação (ex.: trocar a base de contatos) que surgem
      // dentro de uma operação já em andamento (busy=true); resolvem uma decisão, não iniciam outra.
      button.onclick = spec.direct ? spec.run : () => run(spec.run, actions);
      if (spec.gate) { gateButton = button; button.dataset.gate = 'true'; }
      actions.append(button);
    }
    if (actions.children.length) body.append(actions);
    panel.replaceChildren(heading, body);
    refreshGate();
  }

  async function run(fn, actions) {
    if (working || busy) return;
    working = true;
    actions.querySelectorAll('button').forEach(button => button.disabled = true);
    try { await fn(); }
    catch (error) { showError(error.message || 'Falha inesperada no assistente.'); }
    finally {
      working = false;
      if (actions.isConnected) { actions.querySelectorAll('button').forEach(button => button.disabled = false); refreshGate(); }
    }
  }

  function showError(message, step = 1) {
    show({step, title:'Não foi possível continuar', tone:'error', lines:[message, 'Nada foi enviado nem salvo nesta etapa.'],
      primary:{label:'Verificar a caixa novamente', run:checkMailbox}});
  }

  function showStopped() {
    show({step:1, title:'Assistente interrompido', lines:['O pacote continua disponível na caixa para uma próxima tentativa. O que já foi salvo ou enviado continua registrado.'],
      primary:{label:'Recomeçar', run:checkMailbox}});
  }

  function showStart() {
    show({step:1, title:'Buscar o pacote do mês na caixa de e-mail', name:'start',
      lines:['Vou procurar na sua caixa de e-mail (a conta com que você entrou), nos últimos 10 dias, o arquivo .rar mais recente ainda não processado. Nada é aberto sem a sua confirmação.',
        ...(authState.csrf ? [] : [UNLOCK_WIZARD])],
      primary:{label:'Verificar caixa de e-mail', run:checkMailbox}});
  }

  // A sessão muda (desbloqueio, expiração): redesenha os cartões cujo texto depende dela.
  document.addEventListener('auth-state', () => {
    if (working || busy) return;
    if (stage === 'start') showStart();
    else if (stage === 'approval') showApproval();
    else refreshGate();
  });

  // Etapa 1: candidato encontrado na caixa.
  async function checkMailbox() {
    show({step:1, title:'Verificando a caixa de e-mail…', lines:['Consultando a sua caixa de e-mail.']});
    const candidate = await (await api('/wizard/verificar-caixa')).json();
    showCandidate(candidate);
  }

  function showCandidate(candidate) {
    flow = emptyFlow();
    if (!candidate.found) {
      show({step:1, title:'Nenhum pacote novo encontrado',
        lines:['Não há arquivo .rar novo na sua caixa de e-mail nos últimos 10 dias.'],
        primary:{label:'Verificar novamente', run:checkMailbox}});
      return;
    }
    flow.candidate = candidate;
    const received = new Date(candidate.receivedAt);
    const when = isNaN(received) ? candidate.receivedAt : received.toLocaleDateString('pt-BR') + ' às ' + received.toLocaleTimeString('pt-BR', {hour:'2-digit', minute:'2-digit'});
    show({step:1, title:'Pacote encontrado',
      lines:['Localizei esse arquivo .rar vindo de ' + candidate.sender + ' em ' + when + ', é esse mesmo?'],
      facts:['Arquivo: ' + candidate.filename, 'Remetente: ' + candidate.sender, 'Recebido em: ' + when,
        ...(candidate.mailbox ? ['Encontrado na caixa: ' + candidate.mailbox] : [])],
      primary:{label:'Sim, é esse', run:confirmPackage},
      secondary:{label:'Não, procurar outro', run:rejectCandidate}});
  }

  async function rejectCandidate() {
    const token = flow.candidate?.token;
    if (!token) return checkMailbox();
    show({step:1, title:'Procurando outro pacote…', lines:['Marcando este arquivo como recusado.']});
    showCandidate(await (await postJson('/wizard/rejeitar', {token})).json());
  }

  // Etapa 2: baixa e prepara o pacote uma única vez; as etapas 3 e 4 apenas revelam o manifesto.
  async function confirmPackage() {
    const candidate = flow.candidate;
    const outcome = await withProgress(async () => {
      showFileProgress('Abrindo o pacote', candidate.filename + ' · o servidor está extraindo e conferindo os relatórios.');
      const blob = await (await api('/wizard/baixar-pacote?token=' + encodeURIComponent(candidate.token))).blob();
      showFileProgress('Validando o pacote', 'Lendo o resumo preparado pelo servidor.');
      const zip = await JSZip.loadAsync(blob), entry = zip.file('manifest.json');
      if (!entry || !zip.file('planilha.xlsx')) throw Error('O pacote preparado está incompleto.');
      const manifest = JSON.parse(await entry.async('string'));
      if (!/^\d{4}-\d{2}$/.test(manifest.reference || '') || !/^\d{4}-\d{2}$/.test(manifest.report || '')
          || !Array.isArray(manifest.sources) || !manifest.sources.length || !Array.isArray(manifest.attachments))
        throw Error('O resumo do pacote preparado é inválido.');
      // Falha já aqui (com opção de recusar) se algum relatório ou PDF não tiver tipo inequívoco.
      for (const source of manifest.sources) sourceType(manifest.sources, source.name);
      for (const item of manifest.attachments) sourceType(manifest.sources, item.source);
      tell('Pacote ' + candidate.filename + ' validado.');
      return {blob, manifest};
    }, 'Baixando o pacote da caixa de e-mail…');
    if (outcome.error) {
      show({step:2, title:'O pacote não passou na validação', tone:'error',
        lines:[outcome.error.message, 'Nada foi enviado nem salvo. Posso recusar este arquivo e procurar outro na caixa?'],
        primary:{label:'Sim, recusar e procurar outro', run:rejectCandidate},
        secondary:{label:'Não, parar aqui', run:async () => showStopped()}});
      return;
    }
    flow.blob = outcome.value.blob; flow.manifest = outcome.value.manifest;
    showPackage();
  }

  // O manifesto guarda só o nome do relatório de origem, sem a pasta: dois relatórios homônimos de tipos
  // diferentes tornam a categoria ambígua. Nunca escolhe um deles; recusa.
  function sourceType(sources, name) {
    const types = new Set(sources.filter(source => source.name === name).map(source => source.type));
    if (types.size > 1)
      throw Error('Há relatórios de faturamento e de recebimento com o mesmo nome (' + name + '). Renomeie um deles no RAR e envie novamente; nada foi salvo.');
    const [type] = types;
    if (!CATEGORIES.has(type)) throw Error('Não foi possível identificar se ' + name + ' é de faturamento ou recebimento. Nada foi salvo.');
    return type;
  }

  function sourcesOf(type) {
    const sources = flow.manifest.sources.filter(source => source.type === type);
    return {sources, representatives:sources.reduce((sum, source) => sum + (Number(source.representatives) || 0), 0),
      pdfs:flow.manifest.attachments.filter(item => sourceType(flow.manifest.sources, item.source) === type).length};
  }

  function showPackage() {
    const m = flow.manifest, billing = sourcesOf('faturamento'), receipts = sourcesOf('recebimento');
    show({step:2, title:'Pacote íntegro',
      lines:['Referência ' + monthLabel(m.reference) + ' · relatório ' + monthLabel(m.report) + '. Confere?',
        'Se confirmar, eu desmembro, monto os e-mails, confiro os valores nos PDFs e salvo os PDFs na pasta do mês, tudo em sequência. '
          + 'Só paro antes se aparecer algum problema; nenhum e-mail sai sem a sua aprovação no final.'],
      facts:['Planilha de valores: ' + (m.sheetName || 'planilha.xlsx'),
        plural(billing.sources.length, 'relatório de faturamento', 'relatórios de faturamento') + ' · ' + plural(billing.pdfs, 'PDF', 'PDFs'),
        plural(receipts.sources.length, 'relatório de recebimento', 'relatórios de recebimento') + ' · ' + plural(receipts.pdfs, 'PDF', 'PDFs')],
      primary:{label:'Sim, processar tudo', run:processAll},
      secondary:{label:'Não, parar aqui', run:async () => showStopped()}});
  }

  // Etapas 3 a 6 em sequência. O desmembramento já veio pronto do servidor no download do pacote,
  // então as etapas 3 e 4 só registram o resultado; cada etapa seguinte encadeia a próxima e,
  // se algo falhar, mostra o próprio cartão de erro (que retoma a sequência dali).
  async function processAll() {
    flow.notes = [];
    for (const type of ['faturamento', 'recebimento']) {
      const billing = type === 'faturamento', data = sourcesOf(type);
      show({step:billing ? 3 : 4, title:billing ? 'Desmembrando Faturamento…' : 'Desmembrando Recebimento…'});
      flow.notes.push((billing ? 'Faturamento: ' : 'Recebimento: ') + (data.sources.length
        ? plural(data.pdfs, 'PDF individual', 'PDFs individuais') + ' para ' + plural(data.representatives, 'representante', 'representantes')
        : 'nenhum relatório neste pacote'));
    }
    await buildMessages();
  }

  // Tela própria (dentro do assistente) para a troca da base de contatos, no lugar do alerta do navegador.
  function confirmContactsReplace(changed, dropped) {
    return new Promise(resolve => {
      show({step:5, title:'Atualizar a base de contatos?',
        lines:['A base mestre de contatos (contatos/representantes.xlsx) vai substituir o cadastro salvo neste navegador.'],
        facts:[
          ...(changed.length ? [plural(changed.length, 'cadastro atualizado', 'cadastros atualizados') + ': ' + changed.map(item => item.code).join(', ')] : []),
          ...(dropped.length ? [plural(dropped.length, 'cadastro removido (fora da base mestre)', 'cadastros removidos (fora da base mestre)') + ': ' + dropped.join(', ')] : [])],
        primary:{label:'Sim, atualizar', direct:true, run:() => resolve(true)},
        secondary:{label:'Não, cancelar', direct:true, run:() => resolve(false)}});
    });
  }

  // Etapa 5: importa a base mestre e o pacote já preparado pelas mesmas funções da importação manual.
  async function buildMessages() {
    const manifest = flow.manifest, blob = flow.blob;
    const outcome = await withProgress(async () => {
      showFileProgress('Baixando base de contatos', 'contatos/representantes.xlsx');
      const bytes = await (await api('/wizard/contatos-base')).arrayBuffer();
      // replace: somente a base mestre define destinatários; cadastros locais fora dela são removidos.
      const imported = await processContactsFile(new File([bytes], 'representantes.xlsx', {type:XLSX_TYPE}),
        {replace:true, confirm:confirmContactsReplace});
      if (imported === false) return false;
      // Nome sintético MM.AAAA.rar (o anexo real pode ter sufixo); o conteúdo vem do ZIP já baixado.
      const packageName = manifest.reference.slice(5) + '.' + manifest.reference.slice(0, 4) + '.rar';
      await processPackageFile(new File([], packageName), blob);
      // Identidade do lote carregado pelo assistente; qualquer importação manual posterior a substitui.
      flow.loaded = {manifestInfo, attachments};
      $('batch-name').textContent = flow.candidate.filename;
      return true;
    }, 'Montando os e-mails do mês…');
    if (outcome.error) {
      show({step:5, title:'Não foi possível montar os e-mails', tone:'error',
        lines:[outcome.error.message, 'Nada foi enviado nem salvo.'],
        primary:{label:'Tentar montar novamente', run:buildMessages},
        secondary:{label:'Não, parar aqui', run:async () => showStopped()}});
      return;
    }
    if (outcome.value === false) {
      show({step:5, title:'Importação da base cancelada', lines:['Nenhum cadastro foi alterado e nenhum e-mail foi montado.'],
        primary:{label:'Tentar montar novamente', run:buildMessages},
        secondary:{label:'Não, parar aqui', run:async () => showStopped()}});
      return;
    }
    await showAIReview();
  }

  // Etapa 5: conferência antes de liberar a aprovação. As regras (planilha x PDFs) rodam sempre,
  // na hora, sem depender de nada externo; a IA entra por cima só se o servidor tiver chave.
  // Nada é enviado aqui: pendência apontada deixa o representante fora do lote até ser resolvida.
  function ruleFiles(row) {
    return attachments.filter(file => file.code === row.code).map(file => {
      const metas = (manifestInfo.attachments || []).filter(item => item.name === file.name);
      const meta = metas.length === 1 ? metas[0] : null;
      return {name:file.name, type:meta ? sourceType(manifestInfo.sources, meta.source) : '', text:meta?.text || ''};
    });
  }

  function runRules() {
    aiProblems.clear();
    for (const row of monthly) {
      const problems = C.reviewRules(row, ruleFiles(row), manifestInfo.reference);
      if (problems.length) aiProblems.set(row.code, problems.map(problem => 'Conferência: ' + problem));
    }
    render();
    flow.notes.push('Conferência automática (valores e períodos nos PDFs): ' + plural(monthly.length, 'representante conferido', 'representantes conferidos')
      + ', ' + (aiProblems.size ? plural(aiProblems.size, 'com pendência', 'com pendência') + ' (fora do envio até revisar)' : 'nenhuma pendência'));
  }

  async function showAIReview() {
    if (!monthly.length) return autoSave();
    show({step:5, title:'Conferindo valores e PDFs…', name:'ai-review',
      lines:['Checando automaticamente se os valores da planilha, o período e o texto dos PDFs de cada representante batem.']});
    runRules();
    let configured = false;
    try { configured = Boolean((await (await api('/wizard/conferir-ia/status')).json()).configured); }
    catch { configured = false; }
    if (configured) return runAIReview();
    return afterReview();
  }

  // Única parada da sequência nesta etapa: pendência apontada (pelas regras ou pela IA).
  async function afterReview() {
    const flagged = aiProblems.size;
    if (!flagged) return autoSave();
    show({step:5, title:'A conferência apontou pendências', name:'ai-review', tone:'warning',
      lines:[plural(monthly.length, 'representante conferido', 'representantes conferidos') + '. '
        + plural(flagged, 'ficou com pendência', 'ficaram com pendência')
        + '; fica(m) fora do envio e o motivo aparece na tabela da etapa 7. Posso seguir e salvar os PDFs?'],
      facts:[...aiProblems].map(([code, list]) => code + ' — ' + list.join(' · ')),
      primary:{label:'Seguir para salvar os PDFs', run:autoSave}});
  }

  async function runAIReview() {
    const items = monthly.map(row => {
      const contact = contacts.get(row.code);
      const text = ruleFiles(row).map(file => file.text).join('\n---\n');
      const matches = (flow.manifest.orderContacts || []).filter(order => Array.isArray(order.cnpjs) && order.cnpjs.includes(row.cnpj));
      const order = matches.length === 1 ? matches[0] : null;
      return {code:row.code, company:row.company, expectedValue:C.brl(row.total), pdfText:text,
        registeredEmail:(contact?.emails || []).join('; '), registeredCnpj:row.cnpj,
        orderEmail:(order?.emails || []).join('; '), orderCnpj:(order?.cnpjs || []).join('; ')};
    });
    const outcome = await withProgress(async () => {
      const response = await (await postJson('/wizard/conferir-ia', {items})).json();
      return response.results || {};
    }, 'Conferindo com a IA…');
    if (outcome.error) {
      show({step:5, title:'Não foi possível concluir a conferência por IA', tone:'error', name:'ai-review',
        lines:[outcome.error.message, 'As regras automáticas já rodaram. Nada foi enviado nem salvo.'],
        primary:{label:'Tentar de novo', run:runAIReview},
        secondary:{label:'Seguir só com a conferência automática', run:afterReview}});
      return;
    }
    for (const [code, verdict] of Object.entries(outcome.value)) {
      if (verdict && verdict.ok === false && Array.isArray(verdict.problems) && verdict.problems.length)
        aiProblems.set(code, [...(aiProblems.get(code) || []), ...verdict.problems.map(problem => 'IA: ' + problem)]);
    }
    render();
    flow.notes.push('Conferência por IA: ' + plural(items.length, 'representante conferido', 'representantes conferidos'));
    await afterReview();
  }

  // Etapa 7: aprovar e enviar. Os PDFs já foram salvos na etapa 6; o pacote só é concluído aqui.
  function showApproval(notice = '') {
    const pending = monthly.filter(row => issues(row).length).length;
    const summary = plural(monthly.length, 'representante', 'representantes') + ' na tabela abaixo, com o valor total de cada um. '
      + (pending ? plural(pending, 'pendência fica', 'pendências ficam') + ' fora do envio. ' : '')
      + 'Confira a tabela e use “Aprovar tudo” na barra inferior.';
    if (authState.mode === 'preview') {
      // Prévia: nenhum envio é possível; encerrar nunca conclui o pacote.
      show({step:7, title:'E-mails montados · prévia', name:'approval', tone:notice ? 'error' : '', facts:flow.notes,
        lines:[...(notice ? [notice] : []), summary,
          'Modo de prévia: nenhum e-mail pode ser enviado. O pacote continua disponível na caixa para a operação real.'],
        primary:{label:'Encerrar a prévia', run:finishMonth},
        secondary:{label:'Não, parar aqui', run:async () => showStopped()}});
      return;
    }
    // Enviar mensagem por mensagem pela prévia (botão "Enviar somente este e-mail") também conta como
    // envio: se não sobrou nada pendente e algo já foi aceito, o próximo clique só conclui o mês.
    const toSend = monthly.filter(row => reviewed.has(row.code) && !sentCodes.has(row.code) && !issues(row).length);
    const doneSending = !toSend.length && monthly.some(row => sentCodes.has(row.code));
    show({step:7, title:'Aprovar e enviar os e-mails', name:'approval', tone:notice ? 'error' : '', facts:flow.notes,
      lines:[...(notice ? [notice] : []), summary,
        doneSending ? 'Todas as mensagens revisadas já foram enviadas (inclusive se foi uma por uma, pela prévia). Clique abaixo para concluir o pacote do mês.'
          : canSend() ? 'Depois de aprovar, volte aqui para liberar os envios.' : UNLOCK_SEND],
      primary:{label: doneSending ? 'Já enviei — concluir o mês' : 'Posso fazer os envios?', run:sendApproved, gate:true},
      secondary:{label:'Não, parar aqui', run:async () => showStopped()},
      tertiary:{label:'Concluir sem enviar', run:skipSending}});
  }

  // Atalho pedido pelo operador: conclui sem passar pelas confirmações de envio (mensagens já
  // mandadas por fora, ou nenhum envio desejado). Não manda e-mail; avisa quem ficou sem.
  async function skipSending() {
    try { assertLoadedBatch(); } catch (error) { return showRestart(error.message); }
    const missing = monthly.filter(row => !sentCodes.has(row.code));
    if (missing.length) showSendWarning(missing, null);
    else await finishMonth();
  }

  // O botão de envio só libera com SMTP desbloqueado e ao menos uma mensagem revisada (atualizado a cada render()).
  // Ao liberar (ex.: logo após "Aprovar tudo", que fica junto da tabela, longe deste card), rola a tela
  // até o botão: sem isso o operador aprova a tabela e não enxerga o que precisa clicar a seguir.
  function refreshGate() {
    if (!gateButton) return;
    const wasDisabled = gateButton.disabled;
    gateButton.disabled = busy || reviewed.size === 0 || !canSend();
    if (wasDisabled && !gateButton.disabled) gateButton.scrollIntoView({behavior:'smooth', block:'center'});
  }
  new MutationObserver(refreshGate).observe($('review-summary'), {childList:true, characterData:true, subtree:true});

  // O lote na tela precisa ser exatamente o que o assistente montou (uma importação manual o substitui).
  function assertLoadedBatch() {
    if (!flow.loaded || manifestInfo !== flow.loaded.manifestInfo || attachments !== flow.loaded.attachments
        || manifestInfo.reference !== flow.manifest.reference || manifestInfo.report !== flow.manifest.report) {
      const error = Error('O lote na tela foi alterado depois que o assistente montou os e-mails. Nada foi enviado nem salvo; recomece o assistente.');
      error.restart = true;
      throw error;
    }
  }

  function showRestart(message) {
    show({step:7, title:'Lote alterado', tone:'error', lines:[message], primary:{label:'Recomeçar', run:checkMailbox}});
  }

  const NOT_SENT = {
    busy:'Aguarde a operação em andamento terminar e tente de novo.',
    locked:UNLOCK_SEND,
    invalid:'Há mensagens aprovadas que agora estão pendentes ou já foram aceitas. Confira a tabela e tente de novo.',
    cancelled:'Envio cancelado na confirmação. Nenhum e-mail foi enviado.',
    confirmation:'O texto de confirmação não confere (digite exatamente ENVIAR e o número de mensagens). Nenhum e-mail foi enviado.',
  };

  // Envio: mesmo filtro e mesmas travas do botão "Enviar revisados". Conclui o mês quando todos
  // receberam; senão, permanece aqui e nomeia quem ficou sem e-mail.
  async function sendApproved() {
    try { assertLoadedBatch(); } catch (error) { return showRestart(error.message); }
    if (!canSend()) return showApproval(UNLOCK_SEND);
    if (!reviewed.size) return showApproval('Aprove ao menos uma mensagem antes de enviar.');
    const rows = monthly.filter(row => reviewed.has(row.code) && !sentCodes.has(row.code) && !issues(row).length);
    let result = null;
    if (rows.length) {
      result = await sendSelected(rows);
      if (!result?.ran) return showApproval(NOT_SENT[result?.reason] || 'Nenhum e-mail foi enviado.');
    } else if (!monthly.some(row => sentCodes.has(row.code))) {
      return showApproval('Nenhuma mensagem aprovada está pronta para envio.');
    }
    const missing = monthly.filter(row => !sentCodes.has(row.code));
    if (missing.length || result?.failed || result?.interrupted) showSendWarning(missing, result);
    else await finishMonth();
  }

  function missingReason(row) {
    const problems = issues(row);
    if (problems.length) return 'pendência: ' + problems.join(' · ');
    if (!reviewed.has(row.code)) return 'não aprovado';
    return 'falha ou envio não iniciado';
  }

  // Envio parcial: nomeia quem ficou sem e-mail e exige uma escolha consciente antes de concluir.
  function showSendWarning(missing, result) {
    const problem = result?.failed ? 'Envio interrompido no código ' + result.failed.code + ': ' + result.failed.error
      : result?.interrupted ? 'Envio interrompido: ' + result.interrupted : '';
    const count = missing.length;
    show({step:7, title:'Envio incompleto', tone:'warning', name:'send-warning',
      lines:[...(problem ? [problem] : []),
        count ? plural(count, 'representante NÃO recebeu', 'representantes NÃO receberam') + ' o e-mail deste mês:'
          : 'Todos os representantes constam como aceitos ou já registrados, mas houve resultado incerto. Confira o histórico de envios.',
        'Se concluir agora, o pacote do mês não voltará a ser oferecido pela caixa; os que faltam precisarão ser enviados manualmente.'],
      facts:missing.map(row => row.code + ' · ' + row.company + ' — ' + missingReason(row)),
      primary:{label:'Voltar e tentar enviar os que faltam', run:async () => showApproval()},
      secondary:{label:count ? 'Concluir mesmo assim, ciente dos ' + count + ' sem e-mail' : 'Concluir mesmo assim', run:async () => {
        const question = count
          ? 'Confirmo que ' + plural(count, 'representante não recebeu', 'representantes não receberam') + ' o e-mail: '
            + missing.map(row => row.code).join(', ') + '.\n\nConcluir o pacote do mês assim mesmo?'
          : 'Houve resultado incerto no envio. Concluir o pacote do mês assim mesmo?';
        if (!window.confirm(question)) return;
        await finishMonth();
      }}});
  }

  // Fim do mês: só na operação real o pacote deixa de ser oferecido pela caixa (o servidor decide pelo modo).
  async function finishMonth() {
    const result = await (await postJson('/wizard/concluir', {token:flow.candidate.token})).json();
    const preview = authState.mode === 'preview';
    show({step:7, title:result.concluded ? 'Pacote do mês concluído' : preview ? 'Prévia encerrada' : 'Teste encerrado · pacote não concluído',
      tone:result.concluded ? '' : 'warning', name:'done',
      lines:result.concluded
        ? [plural(sentCodes.size, 'mensagem aceita ou já registrada', 'mensagens aceitas ou já registradas') + ' pelo SMTP neste lote.',
           'Os PDFs do mês já estão salvos na pasta padrão.']
        : ['Sem envio real aos representantes (prévia ou teste), o pacote continua disponível na caixa para a operação real.'],
      primary:{label:'Verificar a caixa novamente', run:checkMailbox}});
  }

  // Etapa 6: desmembrados (faturamento/recebimento) + Ordens de Repasse/Recibos de
  // Adiantamento como vieram no pacote + a planilha mensal, na raiz da pasta do mês.
  function archiveFiles() {
    assertLoadedBatch();
    if (!attachments.length) throw Error('Não há PDFs carregados para salvar.');
    const files = attachments.map(file => {
      const metas = manifestInfo.attachments.filter(item => item.name === file.name);
      if (metas.length !== 1) throw Error('O PDF ' + file.name + ' não consta uma única vez no pacote preparado. Nada foi salvo.');
      return {name:file.name, category:sourceType(manifestInfo.sources, metas[0].source), data:pdfBase64(file.bytes)};
    });
    for (const item of passthroughFiles) files.push({name:item.name, category:item.category, data:pdfBase64(item.bytes)});
    if (monthlySheetFile) files.push({name:monthlySheetFile.name, category:'planilha', data:pdfBase64(monthlySheetFile.bytes)});
    return files;
  }

  // Etapa 6 na sequência automática: salva direto na pasta padrão. Se falhar, save() mostra o
  // cartão de salvar (tentar de novo, outra pasta ou pular), como antes.
  async function autoSave() {
    show({step:6, title:'Salvando os PDFs no servidor…', name:'saving', lines:['Gravando na pasta padrão do mês.']});
    await save(null);
  }

  function showSave(errorMessage = '') {
    const m = flow.manifest;
    const folder = m.report.slice(5) + '-' + m.report.slice(0, 4) + ' (ref. ' + m.reference.slice(5) + '-' + m.reference.slice(0, 4) + ')';
    const total = attachments.length + passthroughFiles.length + (monthlySheetFile ? 1 : 0);
    show({step:6, title:'Salvar os PDFs do mês', tone:errorMessage ? 'error' : '', name:'save',
      lines:[...(errorMessage ? [errorMessage] : []),
        'Posso salvar os ' + plural(total, 'arquivo', 'arquivos') + ' na pasta padrão do mês? Depois disso seguimos para aprovar e enviar os e-mails.'],
      facts:['…\\' + m.report.slice(0, 4) + '\\' + folder + '\\Relatórios Faturamentos',
        '…\\' + m.report.slice(0, 4) + '\\' + folder + '\\Relatórios Recebimentos',
        '…\\' + m.report.slice(0, 4) + '\\' + folder + '\\Ordens de Repasses',
        '…\\' + m.report.slice(0, 4) + '\\' + folder + '\\Recibos Adiantamentos',
        '…\\' + m.report.slice(0, 4) + '\\' + folder + '\\' + (monthlySheetFile ? monthlySheetFile.name : 'planilha.xlsx'),
        'Arquivos que já existirem na pasta não são sobrescritos.'],
      primary:{label:'Sim, salvar nessa pasta', run:() => save(null)},
      secondary:{label:'Não, outra pasta', run:async () => {
        const path = window.prompt('Informe o caminho completo de uma pasta já existente, por exemplo D:\\Relatorios ou \\\\servidor\\pasta (as subpastas Relatórios Faturamentos e Relatórios Recebimentos serão criadas nela):');
        if (path === null) return;
        if (!path.trim()) return tell('Informe uma pasta para salvar.', true);
        await save(path.trim());
      }},
      tertiary:{label:'Pular e ir para os e-mails', run:async () => {
        flow.notes.push('PDFs: não salvos (etapa pulada)');
        showApproval();
      }}});
  }

  // Uma falha de validação não consome o token no servidor: o cartão continua para nova tentativa.
  async function save(overridePath) {
    try { await saveNow(overridePath); }
    catch (error) {
      const message = error.message || 'Não foi possível salvar.';
      tell(message, true);
      // Token vencido/desconhecido ou lote trocado: repetir nunca funcionaria, então só resta recomeçar.
      if (error.restart || /token desconhecido ou expirado/i.test(message)) {
        show({step:6, title:'Não foi possível salvar', tone:'error',
          lines:[message, 'Recomece pela verificação da caixa; o pacote continua disponível se ainda não foi concluído.'],
          primary:{label:'Recomeçar', run:checkMailbox}});
      } else showSave(message + ' Tente novamente: arquivos que já estiverem na pasta não são sobrescritos.');
    }
  }

  async function saveNow(overridePath) {
    const files = archiveFiles();
    const result = await (await postJson('/wizard/salvar', {token:flow.candidate.token, reference:manifestInfo.reference,
      report:manifestInfo.report, files, overridePath})).json();
    const facts = [...result.saved.map(name => 'Salvo: ' + name), ...result.skipped.map(item => 'Mantido (' + item.reason + '): ' + item.name)];
    tell(plural(result.saved.length, 'arquivo salvo', 'arquivos salvos') + ' em ' + result.path + '.', Boolean(result.skipped.length));
    flow.notes.push('PDFs salvos em ' + result.path + ': ' + plural(result.saved.length, 'arquivo novo', 'arquivos novos')
      + (result.skipped.length ? ', ' + plural(result.skipped.length, 'já existente mantido', 'já existentes mantidos') : ''));
    flow.notes.push(...facts.filter(fact => fact.startsWith('Mantido')));
    showApproval();
  }

  showStart();
})();
