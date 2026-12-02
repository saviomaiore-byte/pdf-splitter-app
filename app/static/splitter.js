/* PDF transport in bounded parts; source document and final ZIP stay in the browser. */
(function (root) {
    const MAX_BYTES = 4_000_000;

    function mergePages(pages, period) {
        const result = {total_paginas: pages.length, total_vendedores: 0, periodo: period,
            paginas: pages, paginas_sem_vendedor: [], paginas_ambiguas: [], vendedores: []};
        let previous = null;
        for (const page of pages) {
            if (page.origem === 'ambiguo') {
                previous = null;
                result.paginas_ambiguas.push(page.pagina);
            } else if (page.origem === 'direto') {
                previous = page.vendedor;
            }
            if (!previous) {
                result.paginas_sem_vendedor.push(page.pagina);
                continue;
            }
            const last = result.vendedores.at(-1);
            if (last && last.codigo === previous.codigo && last.fim === page.pagina - 1) {
                last.fim = page.pagina;
            } else {
                result.vendedores.push({...previous, inicio: page.pagina, fim: page.pagina, status: 'OK'});
            }
        }
        if (result.paginas_sem_vendedor.length) result.vendedores.forEach(v => v.status = 'ATENÇÃO');
        result.total_vendedores = result.vendedores.length;
        return result;
    }

    async function copyRange(source, start, end) {
        const target = await root.PDFLib.PDFDocument.create();
        const pages = await target.copyPages(source, Array.from({length:end-start}, (_,i) => start+i));
        pages.forEach(p => target.addPage(p));
        return target.save();
    }

    async function request(file, endpoint) {
        const form = new FormData();
        form.append('arquivo', file, file.name);
        const response = await fetch(endpoint, {method:'POST', body:form});
        if (!response.ok) {
            if (response.status === 413) throw new Error('O servidor recusou o tamanho do envio. Use o processamento em partes ou a versão local.');
            let detail;
            try { detail = (await response.json()).detail; } catch (_) { /* Non-JSON platform error. */ }
            throw new Error(typeof detail === 'string' ? detail : `Não foi possível processar o PDF (HTTP ${response.status}).`);
        }
        return response;
    }

    async function analyze(file, progress) {
        if (file.size <= MAX_BYTES) return {file, analysis: await (await request(file,'/analisar')).json()};
        const source = await root.PDFLib.PDFDocument.load(await file.arrayBuffer());
        const count = source.getPageCount();
        const allPages = [];
        let period = null;
        let start = 0;
        while (start < count) {
            let end = Math.min(start + 80, count);
            let bytes = await copyRange(source, start, end);
            while (bytes.length > MAX_BYTES && end - start > 1) {
                end = start + Math.max(1, Math.floor((end - start) / 2));
                bytes = await copyRange(source, start, end);
            }
            if (bytes.length > MAX_BYTES) throw new Error(`A página ${start + 1} excede o limite de envio. Processe este PDF na versão local.`);
            progress(`Analisando páginas ${start + 1}–${end} de ${count}...`);
            const part = new File([bytes], file.name, {type:'application/pdf'});
            const result = await (await request(part,'/analisar')).json();
            if (!Array.isArray(result.paginas) || result.paginas.length !== end-start) {
                throw new Error('O servidor precisa ser atualizado para analisar arquivos em partes.');
            }
            period = period || result.periodo;
            allPages.push(...result.paginas.map(p => ({...p, pagina:p.pagina+start})));
            start = end;
        }
        return {file, source, analysis:mergePages(allPages, period)};
    }

    async function generate(session, progress) {
        const result = session.analysis;
        if (result.paginas_sem_vendedor.length || !result.vendedores.length) {
            throw new Error('Confira as páginas pendentes antes de gerar.');
        }
        // Generate locally for every file: ZIP responses can exceed the platform limit too.
        const source = session.source || await root.PDFLib.PDFDocument.load(await session.file.arrayBuffer());
        const zip = new root.JSZip();
        const names = new Set();
        for (const [i,v] of result.vendedores.entries()) {
            progress(`Gerando PDF ${i+1} de ${result.vendedores.length}...`);
            let name = `${v.codigo} - ${v.nome} - ${result.periodo || ''}.pdf`.replace(/[<>:"/\\|?*\x00-\x1f]/g,'');
            if (names.has(name)) name = name.slice(0,-4)+` - paginas ${v.inicio}-${v.fim}.pdf`;
            names.add(name);
            zip.file(name, await copyRange(source,v.inicio-1,v.fim));
        }
        return zip.generateAsync({type:'blob',compression:'DEFLATE'});
    }
    const api = {analyze, generate, mergePages};
    root.PDFSplitter = api;
    if (typeof module !== 'undefined') module.exports = api;
})(typeof window !== 'undefined' ? window : globalThis);
