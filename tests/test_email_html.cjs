const assert = require('node:assert/strict');
const C = require('../app/static/email-core.js');

const row = {fixed:450000, received:128040, advance:0, discount:35000, total:543040};
const contact = {company:'Representações Exemplo', person:'Rafael', greeting:'Rafael <teste>', emails:['rafael@example.com']};
const settings = {report:'2026-10', reference:'2026-09', cc:'', signature:'Financeiro · Empresa Exemplo'};
const files = [{name:'10000383 - Faturamento 1.pdf'}, {name:'10000383 - Recebimento <2>.pdf'}];

const html = C.htmlMessage(row, contact, settings, files);
assert.match(html, /Relatórios mensais de comissões/);
assert.match(html, /Referência 09\/2026/);
assert.match(html, /Relatório 10\/2026/);
assert.match(html, /R\$\s?5\.430,40/);
assert.match(html, /ANEXOS · 2 PDFS/);
assert.match(html, /Faturamento 1\.pdf/);
assert.match(html, /Recebimento &lt;2&gt;\.pdf/);
assert.match(html, /Rafael &lt;teste&gt;/);
assert.doesNotMatch(html, /<teste>|<2>/);
assert.match(html, /Financeiro · Empresa Exemplo/);
assert.match(C.message(row, contact, settings).body, /referência ao mês 09\/2026/);
assert.throws(() => C.htmlMessage(row, contact, {...settings, reference:''}, files), /Preencha mês/);
console.log('HTML de e-mail: conteúdo, valores, anexos, períodos e escape PASS');
