const assert = require('node:assert/strict');
const splitter = require('../app/static/splitter.js');
const a={codigo:'2',nome:'FULANO'}, b={codigo:'3',nome:'OUTRO'};
let r=splitter.mergePages([
 {pagina:1,vendedor:a,origem:'direto'},
 {pagina:2,vendedor:null,origem:'continuacao'},
 {pagina:3,vendedor:b,origem:'direto'}],null);
assert.deepEqual(r.vendedores.map(v=>[v.codigo,v.inicio,v.fim]),[['2',1,2],['3',3,3]]);
r=splitter.mergePages([
 {pagina:1,vendedor:a,origem:'direto'},
 {pagina:2,vendedor:null,origem:'ambiguo'},
 {pagina:3,vendedor:null,origem:'continuacao'},
 {pagina:4,vendedor:b,origem:'direto'}],null);
assert.deepEqual(r.paginas_sem_vendedor,[2,3]);
assert.deepEqual(r.paginas_ambiguas,[2]);
assert.deepEqual(r.vendedores.map(v=>[v.inicio,v.fim]),[[1,1],[4,4]]);
console.log('Client continuity and ambiguity: PASS');
