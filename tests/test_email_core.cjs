const assert = require('node:assert/strict');
const C = require('../app/static/email-core.js');
const headers = ['Cód','Representante','CNPJ','Responsável','Fixo Mensal','Adto. Eventual','Recebimento','Desc. Adiantamento','Total fixo mensal + comissões variáveis'];
const row = [10000146,'Empresa','32.829.048/0001-01','Pessoa',12550,7000,null,null,19550];
const sheets = r => [{name:'Mensal',rows:[[],headers,...r]}];
const parsed = C.commissions(sheets([row]))[0];
assert.equal(parsed.advance,700000);
assert.equal(parsed.received,0);
assert.equal(parsed.total,1955000);
const msg = C.message(parsed,{company:'Empresa',person:'Pessoa',emails:['teste@example.com']},{report:'2026-10',reference:'2026-09',cc:'vanessa@example.com',signature:''});
assert.equal(msg.from,'financeiro@empresa.exemplo.com.br');
assert.deepEqual(msg.to,['teste@example.com']);
assert.deepEqual(msg.cc,['copia1@empresa.exemplo.com.br','copia2@empresa.exemplo.com.br']);
assert.ok(!msg.subject.startsWith('[TESTE] '));
C.setDeliveryMode('test');
const testMessage = C.message(parsed,{company:'Empresa',person:'Pessoa',emails:['teste@example.com']},{report:'2026-10',reference:'2026-09',cc:'',signature:''});
assert.deepEqual(testMessage.to,['teste1@exemplo.com.br','teste2@exemplo.com.br']);
assert.deepEqual(testMessage.cc,[]);
assert.ok(testMessage.subject.startsWith('[TESTE] '));
C.setDeliveryMode('preview');
assert.match(msg.body,/Adiantamento\/Eventual \(\+\): R\$\s7\.000,00/);
assert.match(msg.subject,/10\/2026 \(ref\.: 09\/2026\)/);
assert.throws(()=>C.commissions(sheets([row,row])),/repetido/);
const wrong = [...row]; wrong[8]=19551;
assert.throws(()=>C.commissions(sheets([wrong])),/diverge/);
const missing = [...row]; missing[8]=null;
assert.throws(()=>C.commissions(sheets([missing])),/Total ausente/);
const uncached = [...row]; uncached[5]=NaN;
assert.throws(()=>C.commissions(sheets([uncached])),/inválido/);
const cents=[...row]; cents[4]=0.1; cents[5]=0.2; cents[8]=0.30000000000000004;
assert.equal(C.commissions(sheets([cents]))[0].total,30);
assert.throws(()=>C.commissions([...sheets([row]),...sheets([row])]),/Mais de uma/);
assert.throws(()=>C.emails('teste@example.com\r\nBcc: outro@example.com'));
assert.deepEqual(C.emails('teste@example.com; outro@example.com'),['teste@example.com','outro@example.com']);
assert.equal(C.code('0002'),'2');
const monthlyRows = [{code:'10000039', cnpj:'27063134000108', company:'JR'}];
const registered = new Map([['10000039', {code:'10000039', cnpj:'27063134000108', emails:['certo@example.com']}]]);
const orders = [{cnpjs:['27063134000108'], emails:['errado@example.com']}];
assert.deepEqual(C.orderEmailMismatches(monthlyRows, registered, orders), ['10000039']);
assert.deepEqual(C.orderEmailMismatches(monthlyRows, new Map(), orders), []); // no registered contact: not our job to flag
console.log('PASS: importação, centavos, mapeamento, duplicidade, totais, fórmula ausente, múltiplas tabelas e e-mails.');


// Conferência por regras (sem IA)
{
  const pad = 'x'.repeat(300);
  const receiptText = 'Lista da comissão do Vendedor - Por Recebimento\nRecebimento: De 01/05/2023 a 31/08/2026   Emissão: De 01/05/2023 a 31/08/2026\n3.050,77\n' + pad;
  const base = {code:'10000039', received:305077};
  const receipt = {name:'10000039 - JR.pdf', type:'recebimento', text:receiptText};
  const billing = {name:'10000039 - JR fat.pdf', type:'faturamento', text:'Por Faturamento\nEmissão: De 01/05/2023 a 30/04/2024\n' + pad};
  assert.equal(C.plainBrl(305077), '3.050,77');
  assert.equal(C.plainBrl(5), '0,05');
  assert.equal(C.plainBrl(123456789), '1.234.567,89');
  // Tudo certo: valor presente, período = referência; faturamento antigo não é apontado.
  assert.deepEqual(C.reviewRules(base, [receipt, billing], '2026-08'), []);
  // Valor da planilha diferente do impresso.
  assert.match(C.reviewRules({...base, received:305078}, [receipt], '2026-08').join('|'), /3\.050,78.*não aparece/);
  // Recebimento de outro mês.
  assert.match(C.reviewRules(base, [receipt], '2026-09').join('|'), /termina em 08\/2026.*09\/2026/);
  // Planilha com recebimento, mas só PDF de faturamento.
  assert.match(C.reviewRules(base, [billing], '2026-08').join('|'), /não há PDF de recebimento/);
  // Sem nenhum PDF: já é "Sem PDF" no cartão, não duplica.
  assert.deepEqual(C.reviewRules(base, [], '2026-08'), []);
  // Recebimento zerado na planilha: não exige PDF de recebimento nem aponta o que existir.
  assert.deepEqual(C.reviewRules({...base, received:0}, [billing], '2026-08'), []);
  assert.deepEqual(C.reviewRules({...base, received:0}, [receipt, billing], '2026-08'), []);
  // PDF sem texto (imagem) e período ilegível.
  assert.match(C.reviewRules({...base, received:0}, [{...billing, text:''}], '2026-08').join('|'), /pouco ou nenhum texto/);
  assert.match(C.reviewRules({...base, received:0}, [{...receipt, text:'sem periodo ' + pad}], '2026-08').join('|'), /período/);
  // O valor só conta no cabeçalho: o mesmo número lá no fim do PDF não vale.
  const late = {...receipt, text:receiptText.replace('3.050,77', '') + '\n'.repeat(50) + '3.050,77\n'};
  assert.match(C.reviewRules(base, [late], '2026-08').join('|'), /não aparece/);
}
