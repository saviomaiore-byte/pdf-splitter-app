(function (root) {
  'use strict';
  const norm = v => String(v ?? '').normalize('NFD').replace(/[\u0300-\u036f]/g, '').trim().toLowerCase();
  const digits = v => String(v ?? '').replace(/\D/g, '');
  // Web Crypto is unavailable on plain HTTP over a LAN IP. Keep ZIP imports usable there.
  function sha256Local(bytes) {
    const k = [
      0x428a2f98,0x71374491,0xb5c0fbcf,0xe9b5dba5,0x3956c25b,0x59f111f1,0x923f82a4,0xab1c5ed5,
      0xd807aa98,0x12835b01,0x243185be,0x550c7dc3,0x72be5d74,0x80deb1fe,0x9bdc06a7,0xc19bf174,
      0xe49b69c1,0xefbe4786,0x0fc19dc6,0x240ca1cc,0x2de92c6f,0x4a7484aa,0x5cb0a9dc,0x76f988da,
      0x983e5152,0xa831c66d,0xb00327c8,0xbf597fc7,0xc6e00bf3,0xd5a79147,0x06ca6351,0x14292967,
      0x27b70a85,0x2e1b2138,0x4d2c6dfc,0x53380d13,0x650a7354,0x766a0abb,0x81c2c92e,0x92722c85,
      0xa2bfe8a1,0xa81a664b,0xc24b8b70,0xc76c51a3,0xd192e819,0xd6990624,0xf40e3585,0x106aa070,
      0x19a4c116,0x1e376c08,0x2748774c,0x34b0bcb5,0x391c0cb3,0x4ed8aa4a,0x5b9cca4f,0x682e6ff3,
      0x748f82ee,0x78a5636f,0x84c87814,0x8cc70208,0x90befffa,0xa4506ceb,0xbef9a3f7,0xc67178f2
    ];
    const h = new Uint32Array([0x6a09e667,0xbb67ae85,0x3c6ef372,0xa54ff53a,0x510e527f,0x9b05688c,0x1f83d9ab,0x5be0cd19]);
    const words = new Uint32Array(64), bitLength = bytes.length * 8;
    const blocks = Math.ceil((bytes.length + 9) / 64), paddedLength = blocks * 64;
    for (let block = 0; block < blocks; block++) {
      for (let i = 0; i < 16; i++) {
        let word = 0;
        for (let j = 0; j < 4; j++) {
          const pos = block * 64 + i * 4 + j;
          const value = pos < bytes.length ? bytes[pos] : pos === bytes.length ? 0x80
            : pos >= paddedLength - 8 ? Math.floor(bitLength / 2 ** ((paddedLength - 1 - pos) * 8)) & 255 : 0;
          word = (word << 8) | value;
        }
        words[i] = word;
      }
      for (let i = 16; i < 64; i++) {
        const a = words[i - 15], b = words[i - 2];
        const s0 = (a >>> 7 | a << 25) ^ (a >>> 18 | a << 14) ^ (a >>> 3);
        const s1 = (b >>> 17 | b << 15) ^ (b >>> 19 | b << 13) ^ (b >>> 10);
        words[i] = words[i - 16] + s0 + words[i - 7] + s1;
      }
      let [a,b,c,d,e,f,g,q] = h;
      for (let i = 0; i < 64; i++) {
        const s1 = (e >>> 6 | e << 26) ^ (e >>> 11 | e << 21) ^ (e >>> 25 | e << 7);
        const choose = (e & f) ^ (~e & g);
        const t1 = q + s1 + choose + k[i] + words[i];
        const s0 = (a >>> 2 | a << 30) ^ (a >>> 13 | a << 19) ^ (a >>> 22 | a << 10);
        const majority = (a & b) ^ (a & c) ^ (b & c);
        const t2 = s0 + majority;
        q = g; g = f; f = e; e = (d + t1) >>> 0;
        d = c; c = b; b = a; a = (t1 + t2) >>> 0;
      }
      for (const [i, value] of [a,b,c,d,e,f,g,q].entries()) h[i] = (h[i] + value) >>> 0;
    }
    return [...h].map(word => word.toString(16).padStart(8, '0')).join('');
  }
  async function sha256(bytes) {
    if (!globalThis.crypto?.subtle) return sha256Local(bytes);
    const digest = await globalThis.crypto.subtle.digest('SHA-256', bytes);
    return [...new Uint8Array(digest)].map(byte => byte.toString(16).padStart(2, '0')).join('');
  }
  function code(v) {
    const s = String(v ?? '').trim();
    if (!/^\d+$/.test(s)) throw Error('Código de representante inválido: ' + s);
    return s.replace(/^0+(?=\d)/, '');
  }
  function emails(v, optional = false) {
    const list = [...new Set(String(v ?? '').split(/[;,]/).map(s => s.trim()).filter(Boolean))];
    if ((!optional && !list.length) || list.some(s => !/^[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+$/.test(s))) throw Error('Informe e-mails válidos, separados por ponto e vírgula.');
    return list;
  }
  function money(v, empty = true) {
    if (v === null || v === undefined || v === '') {
      if (empty) return 0;
      throw Error('Total ausente ou fórmula sem resultado salvo. Abra e salve a planilha no Excel.');
    }
    if (typeof v !== 'number' || !Number.isFinite(v) || v < 0 || v > 1e10) throw Error('Valor monetário inválido. Use células numéricas e valores não negativos.');
    return Math.round((v + Number.EPSILON) * 100);
  }
  function table(sheets, required) {
    const found = [];
    for (const sheet of sheets) for (let i = 0; i < Math.min(sheet.rows.length, 25); i++) {
      const headers = sheet.rows[i].map(norm);
      if (required.every(h => headers.includes(h))) found.push({sheet, start:i + 1, headers});
    }
    if (found.length !== 1) throw Error(found.length ? 'Mais de uma tabela compatível. Importe um arquivo com uma única tabela.' : 'Cabeçalhos esperados não encontrados: ' + required.join(', '));
    return found[0];
  }
  function contacts(sheets) {
    const t = table(sheets, ['codigo', 'representante (responsavel)', 'empresa', 'cnpj', 'e-mail']);
    const result = [], seen = new Set();
    for (const row of t.sheet.rows.slice(t.start)) {
      const get = h => row[t.headers.indexOf(h)];
      if (row.every(v => v == null || v === '')) continue;
      const id = code(get('codigo'));
      if (seen.has(id)) throw Error('Código repetido na base: ' + id);
      seen.add(id);
      const company = String(get('empresa') || '').trim(), person = String(get('representante (responsavel)') || '').trim();
      if (!company || !person || digits(get('cnpj')).length !== 14) throw Error('Empresa, responsável ou CNPJ incompleto no código ' + id);
      result.push({code:id, company, person, cnpj:digits(get('cnpj')), emails:emails(get('e-mail'))});
    }
    if (!result.length) throw Error('Base sem representantes.');
    return result;
  }
  function commissions(sheets) {
    const t = table(sheets, ['cod', 'representante', 'cnpj', 'responsavel', 'fixo mensal', 'adto. eventual', 'recebimento', 'desc. adiantamento', 'total fixo mensal + comissoes variaveis']);
    const result = [], seen = new Set();
    for (const row of t.sheet.rows.slice(t.start)) {
      const get = h => row[t.headers.indexOf(h)];
      if ((get('cod') == null || get('cod') === '') && !get('representante')) continue; // rodapé de totais
      const id = code(get('cod'));
      if (seen.has(id)) throw Error('Código repetido na planilha mensal: ' + id);
      seen.add(id);
      try {
        const fixed = money(get('fixo mensal')), advance = money(get('adto. eventual')), received = money(get('recebimento')), discount = money(get('desc. adiantamento')), total = money(get('total fixo mensal + comissoes variaveis'), false);
        if (fixed + advance + received - discount !== total) throw Error('Total diverge da soma das parcelas.');
        if (digits(get('cnpj')).length !== 14) throw Error('CNPJ incompleto.');
        result.push({code:id, company:String(get('representante')).trim(), person:String(get('responsavel') || '').trim(), cnpj:digits(get('cnpj')), fixed, advance, received, discount, total});
      } catch(e) { throw Error('Código ' + id + ': ' + e.message); }
    }
    if (!result.length) throw Error('Planilha mensal sem representantes.');
    return result;
  }
  function month(v) {
    if (!/^\d{4}-(0[1-9]|1[0-2])$/.test(v)) throw Error('Preencha mês do relatório e mês de referência.');
    return v.slice(5) + '/' + v.slice(0,4);
  }
  const brl = cents => (cents / 100).toLocaleString('pt-BR', {style:'currency', currency:'BRL'});
  const sender = Object.freeze({address:'financeiro@empresa.exemplo.com.br', provider:'Hostinger SMTP'});
  const delivery = {mode:'preview', to:Object.freeze(['teste1@exemplo.com.br', 'teste2@exemplo.com.br']),
    cc:Object.freeze(['copia1@empresa.exemplo.com.br', 'copia2@empresa.exemplo.com.br'])};
  function setDeliveryMode(mode) {
    if (!['preview','test','live'].includes(mode)) throw Error('Modo de envio desconhecido.');
    delivery.mode = mode;
  }
  const escapeHtml = value => String(value ?? '').replace(/[&<>"']/g, char => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
  function message(row, contact, settings) {
    const report = month(settings.report), reference = month(settings.reference);
    const greeting = contact.greeting || String(contact.person || '').trim().split(/\s+/)[0];
    const recipient = emails(contact.emails.join(';'));
    if (recipient.length > 5) throw Error('Há mais de 5 e-mails para este representante. Revise o cadastro.');
    const testing = delivery.mode === 'test';
    return {from:sender.address, to:testing ? [...delivery.to] : recipient,
      cc:testing ? [] : [...delivery.cc],
      subject:`${testing ? '[TESTE] ' : ''}RELATÓRIOS ${report} (ref.: ${reference}) - ${contact.company}`,
      body:`Boa tarde ${greeting}, tudo bem?\n\nEstamos enviando em anexo os relatórios mensais de comissões com referência ao mês ${reference}.\n\nDESCRITIVO\nComissão/Mensal (+): ${brl(row.fixed)}\nComissão/Recebimento (+): ${brl(row.received)}\nAdiantamento/Eventual (+): ${brl(row.advance)}\nDesconto/Adiantamento (-): ${brl(row.discount)}\nValor Total: ${brl(row.total)}\n\nQualquer dúvida, estamos à disposição.\n\nAtenciosamente,\n${settings.signature || 'Financeiro · Empresa Exemplo'}`};
  }
  function htmlMessage(row, contact, settings, files = []) {
    message(row, contact, settings); // Valida meses e destinatários como na versão em texto.
    const report = escapeHtml(month(settings.report)), reference = escapeHtml(month(settings.reference));
    const greeting = escapeHtml(contact.greeting || String(contact.person || '').trim().split(/\s+/)[0]);
    const signature = escapeHtml(settings.signature || 'Financeiro · Empresa Exemplo').replace(/\r?\n/g, '<br>');
    const money = value => escapeHtml(brl(value));
    const line = (label, amount, sign, tone = '') => `<tr><td style="padding:10px 0;border-top:1px solid #e8ebee;color:${tone === 'zero' ? '#8b939a' : '#2b353f'};font-size:14px;">${label}</td><td align="right" style="padding:10px 0;border-top:1px solid #e8ebee;color:${tone === 'negative' ? '#a4472f' : tone === 'zero' ? '#8b939a' : '#2b353f'};font-size:14px;font-weight:600;white-space:nowrap;">${sign}${money(amount)}</td></tr>`;
    const attachmentRows = files.map((file, index) => `<tr><td style="padding:10px 14px;${index ? 'border-top:1px solid #e8ebee;' : ''}font-size:12px;color:#2b353f;overflow-wrap:anywhere;"><b style="color:#164573;font-size:10px;">PDF</b>&nbsp; ${escapeHtml(file.name)}</td></tr>`).join('');
    const attachments = files.length ? `<tr><td style="padding:16px 26px 4px;"><div style="font-size:11px;font-weight:700;letter-spacing:1px;color:#7a838c;padding-bottom:8px;">ANEXOS · ${files.length} PDF${files.length === 1 ? '' : 'S'}</div><table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#f8fafc;border:1px solid #e3e8ec;border-radius:10px;">${attachmentRows}</table></td></tr>` : '';
    return `<!doctype html><html lang="pt-BR"><head><meta charset="utf-8"></head><body style="margin:0;padding:0;background:#f3f6f9;"><table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#f3f6f9;font-family:Arial,Helvetica,sans-serif;"><tr><td style="padding:22px 12px;"><table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="max-width:600px;margin:0 auto;background:#ffffff;border:1px solid #dde3e8;border-radius:12px;overflow:hidden;">
      <tr><td style="background:#1f4e79;padding:16px 26px;"><table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr><td><img src="cid:logo-header@empresa.exemplo.com.br" width="40" height="37" alt="Empresa Exemplo" style="display:block;border:0;"></td><td align="right" style="color:#d5e9f7;font-size:11px;letter-spacing:1.2px;font-weight:700;">COMISSÕES</td></tr></table></td></tr>
      <tr><td style="padding:26px 26px 4px;"><div style="font-size:21px;line-height:1.25;color:#183b5c;font-weight:700;">Relatórios mensais de comissões</div><div style="margin-top:12px;"><span style="display:inline-block;background:#e9eff4;color:#143f6a;border-radius:20px;padding:5px 11px;font-size:11px;font-weight:700;">Referência ${reference}</span>&nbsp;<span style="display:inline-block;background:#f1f4f7;color:#555e66;border-radius:20px;padding:5px 11px;font-size:11px;font-weight:700;">Relatório ${report}</span></div></td></tr>
      <tr><td style="padding:18px 26px 2px;font-size:15px;line-height:1.6;color:#2b353f;">Boa tarde, ${greeting}, tudo bem?<br><br>Estamos enviando em anexo os relatórios mensais de comissões com referência ao mês <b>${reference}</b>.</td></tr>
      <tr><td style="padding:18px 26px 4px;"><table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#eaf0f6;border:1px solid #bfcfdf;border-radius:10px;"><tr><td style="padding:15px 18px;"><div style="font-size:11px;font-weight:700;letter-spacing:1px;color:#3d5c7a;">VALOR TOTAL DO PERÍODO</div><div style="font-size:30px;font-weight:700;color:#1f4e79;margin-top:3px;">${money(row.total)}</div></td></tr></table></td></tr>
      <tr><td style="padding:14px 26px 2px;"><div style="font-size:11px;font-weight:700;letter-spacing:1px;color:#7a838c;padding-bottom:6px;">DESCRITIVO</div><table role="presentation" width="100%" cellpadding="0" cellspacing="0">${line('Comissão / Mensal',row.fixed,'+ ')}${line('Comissão / Recebimento',row.received,'+ ')}${line('Adiantamento / Eventual',row.advance,row.advance ? '+ ' : '',row.advance ? '' : 'zero')}${line('Desconto / Adiantamento',row.discount,row.discount ? '− ' : '',row.discount ? 'negative' : 'zero')}<tr><td style="padding:12px 0 4px;border-top:2px solid #183b5c;color:#183b5c;font-size:14px;font-weight:700;">Valor total</td><td align="right" style="padding:12px 0 4px;border-top:2px solid #183b5c;color:#183b5c;font-size:14px;font-weight:700;white-space:nowrap;">${money(row.total)}</td></tr></table></td></tr>
      ${attachments}
      <tr><td style="padding:20px 26px 26px;font-size:15px;line-height:1.6;color:#2b353f;">Qualquer dúvida, estamos à disposição.<br><br>Atenciosamente,<br><img src="cid:logo-footer@empresa.exemplo.com.br" width="150" height="32" alt="${signature}" style="display:block;border:0;margin-top:6px;"></td></tr>
      <tr><td style="background:#f5f8fb;border-top:1px solid #e3e8ec;padding:13px 26px;font-size:11px;line-height:1.5;color:#7a838c;">Relatórios mensais de comissões · Empresa Exemplo</td></tr>
    </table></td></tr></table></body></html>`;
  }
  function orderEmailMismatches(monthlyRows, registeredContacts, orderContacts) {
    const mismatched = [];
    for (const row of monthlyRows) {
      const contact = registeredContacts.get(row.code);
      if (!contact) continue; // sem cadastro: já sinalizado por "E-mail não cadastrado", não é tarefa desta função.
      const matches = (orderContacts || []).filter(order => Array.isArray(order.cnpjs) && order.cnpjs.includes(row.cnpj));
      if (matches.length !== 1 || !Array.isArray(matches[0].emails) || matches[0].emails.length !== 1) continue;
      const orderEmail = matches[0].emails[0].toLowerCase();
      if (!contact.emails.some(email => email.toLowerCase() === orderEmail)) mismatched.push(row.code);
    }
    return mismatched;
  }
  // Conferência por regras (sem IA): compara a planilha com o que está impresso nos PDFs do
  // representante. files: [{name, type, text}] com o texto já extraído; reference: "AAAA-MM".
  // Só aponta divergência clara; na dúvida (ex.: Faturamento, que não traz os valores da planilha)
  // não aponta nada. Devolve frases curtas; vazio = nada a apontar.
  function plainBrl(cents) {
    const abs = Math.abs(cents), whole = String(Math.floor(abs / 100)).replace(/\B(?=(\d{3})+(?!\d))/g, '.');
    return (cents < 0 ? '-' : '') + whole + ',' + String(abs % 100).padStart(2, '0');
  }
  function reviewRules(row, files, reference) {
    const problems = [];
    for (const file of files) {
      if (String(file.text || '').trim().length < 200) problems.push('O PDF ' + file.name + ' tem pouco ou nenhum texto legível (pode ser imagem); confira manualmente.');
    }
    const receipts = files.filter(file => file.type === 'recebimento');
    for (const file of receipts) {
      const periods = [...String(file.text || '').matchAll(/Recebimento:\s*De\s+\d{2}\/\d{2}\/\d{4}\s+a\s+(\d{2})\/(\d{2})\/(\d{4})/g)];
      if (!periods.length) problems.push('Não foi possível ler o período do relatório de recebimento ' + file.name + '.');
      else if (periods[0][3] + '-' + periods[0][2] !== reference)
        problems.push('O relatório de recebimento termina em ' + periods[0][2] + '/' + periods[0][3] + ', mas o mês de referência é ' + reference.slice(5) + '/' + reference.slice(0, 4) + '.');
    }
    if (row.received > 0 && files.length) {
      const wanted = plainBrl(row.received);
      if (!receipts.length) problems.push('A planilha tem Recebimento de R$ ' + wanted + ', mas não há PDF de recebimento.');
      else if (!receipts.some(file => String(file.text || '').split('\n').slice(0, 40).join('\n').includes(wanted)))
        problems.push('O valor de Recebimento da planilha (R$ ' + wanted + ') não aparece no PDF de recebimento.');
    }
    return problems;
  }
  const api = {norm, digits, code, emails, contacts, commissions, message, htmlMessage, brl, sha256, sender, delivery, setDeliveryMode, orderEmailMismatches, reviewRules, plainBrl};
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.EmailCore = api;
})(typeof window !== 'undefined' ? window : globalThis);
