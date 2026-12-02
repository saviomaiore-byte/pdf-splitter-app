<div align="center">

# ✂️ PDF Splitter

**Desmembra o relatório de comissões em um PDF por representante, confere os valores e prepara os e-mails do mês.**

![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)
![PyMuPDF](https://img.shields.io/badge/PyMuPDF-PDF-E32025)
![JavaScript](https://img.shields.io/badge/JavaScript-puro-F7DF1E?logo=javascript&logoColor=black)
![Microsoft 365](https://img.shields.io/badge/login-Microsoft%20365-0078D4?logo=microsoft&logoColor=white)

<img src="docs/prints/2-analise.png" alt="Resultado da análise de um PDF com 5 vendedores" width="820">

</div>

---

## 💡 O problema

Todo mês chega um único PDF com a comissão de **todos** os representantes. Alguém precisava abrir o arquivo, achar onde começava e terminava cada um, salvar as páginas, conferir os valores contra a planilha, montar um e-mail por representante e anexar o PDF certo. Era um trabalho manual, lento e fácil de errar, com o risco de mandar o PDF de uma pessoa para outra.

## ✅ A solução

O app faz o caminho todo, com uma **confirmação humana antes de cada passo importante**:

1. **Lê o PDF** e encontra o código e o nome de cada vendedor, agrupando as páginas dele (mesmo quando só a primeira traz o cabeçalho).
2. **Detecta o tipo de relatório** (*por faturamento* ou *por recebimento*) e o **período**.
3. **Gera um PDF por vendedor**, com nome padronizado: `código - nome - período.pdf`.
4. **Confere** cada valor da planilha mensal, o cadastro de e-mails e o PDF anexado.
5. **Monta a mensagem** de cada representante e mostra a prévia exata do e-mail antes de qualquer envio.

## 📸 Telas

| Início | Análise do PDF |
|:---:|:---:|
| <img src="docs/prints/1-inicio.png" width="420"> | <img src="docs/prints/2-analise.png" width="420"> |
| **Lote de e-mails para conferir** | **Prévia da mensagem** |
| <img src="docs/prints/3-lote.png" width="420"> | <img src="docs/prints/4-previa-email.png" width="420"> |
| **Assistente do mês** | **No celular** |
| <img src="docs/prints/5-assistente.png" width="420"> | <img src="docs/prints/6-celular.png" width="200"> |

> Todas as telas usam **dados fictícios**: empresas, pessoas, valores e e-mails inventados.

## ✨ Funcionalidades

- **Assistente do mês** em 7 passos: busca o pacote `.rar` na caixa de e-mail, confirma, desmembra *Faturamento* e *Recebimento*, confere valores e PDFs, salva e prepara os envios.
- **Conferência por representante:** destinatários e cópias, valores contra a planilha, período e abertura de cada PDF. O botão de envio só libera quando as quatro conferências estão marcadas.
- **Validações que bloqueiam o envio:** total que não bate com a soma das parcelas, CNPJ incompleto, código repetido, PDF duplicado com outro nome, anexo sem código no nome.
- **Valores em centavos inteiros**, sem erro de arredondamento de ponto flutuante.
- **Três modos de entrega** (`preview`, `test`, `live`). No modo prévia o servidor recusa qualquer envio, e no modo teste tudo vai só para endereços de teste.
- **Conferência por IA (opcional)** dos PDFs gerados.
- **Histórico de revisões** guardado apenas no navegador.

## 🛠️ Tecnologias

- **Backend:** Python, FastAPI e PyMuPDF
- **Frontend:** HTML, CSS e JavaScript puros (sem build), com `pdf-lib` e `JSZip` para ler e empacotar PDFs no navegador
- **E-mail:** SMTP e leitura de caixa por IMAP; login de operadores validado na própria caixa de e-mail
- **Testes:** 113 testes em Python (`unittest`) e testes de JavaScript em Node

## 🔒 Segurança e cuidados

- A **senha da caixa de e-mail nunca é gravada**: fica só na memória da sessão e é validada de verdade a cada login.
- **Sessão com cookie e token CSRF**, e checagem da origem em toda requisição que altera algo.
- Anexos **conferidos por hash SHA-256**, para garantir que o PDF enviado é o que foi revisado.
- Cadastros reais (`vendedores.json`, contatos, histórico) ficam **fora do Git**. O repositório traz apenas exemplos fictícios.

## ▶️ Como rodar

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Abra `http://localhost:8000`. A tela de e-mails fica em `/static/emails.html` e, sem configuração, abre em **modo prévia** (nada é enviado).

Para usar o cadastro real de vendedores, copie `app/vendedores.exemplo.json` para `app/vendedores.json` e preencha `código → nome`.

Para rodar os testes:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt -r requirements-email.txt
.\.venv\Scripts\python.exe -m unittest discover -s tests
```

### API principal

| Método | Caminho | Função |
|---|---|---|
| `GET` | `/` | Interface |
| `POST` | `/analisar` | Recebe o PDF e devolve a análise em JSON |
| `POST` | `/gerar` | Recebe o PDF e devolve o ZIP com um PDF por vendedor |
| `POST` | `/preparar-pacote` | Desmembra o pacote mensal e confere a planilha |
