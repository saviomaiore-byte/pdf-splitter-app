import sys
from pathlib import Path

from main import analisar_documento, identificar_rotulo_relatorio

# Força UTF-8 na saída, evitando acentos quebrados no terminal (ex.: PowerShell).
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

PASTA_ENTRADA = Path(__file__).resolve().parent.parent / "entrada"


def analisar_pdf(caminho):
    with open(caminho, "rb") as arquivo:
        conteudo = arquivo.read()

    resultado = analisar_documento(conteudo)
    periodo = identificar_rotulo_relatorio(conteudo, caminho)

    print(f"Total de páginas: {resultado['total_paginas']}")
    print(f"Vendedores encontrados: {resultado['total_vendedores']}")

    if periodo:
        print(f"Período/tipo identificado: {periodo}")

    print()

    for numero, vendedor in enumerate(resultado["vendedores"], start=1):
        paginas = vendedor["fim"] - vendedor["inicio"] + 1
        status = vendedor.get("status", "OK")

        print(
            f"{numero}. {vendedor['codigo']} - {vendedor['nome']} | "
            f"páginas {vendedor['inicio']}-{vendedor['fim']} "
            f"({paginas} páginas) [{status}]"
        )

    if resultado["paginas_sem_vendedor"]:
        print()
        print(
            "Páginas sem vendedor identificado: "
            + ", ".join(str(p) for p in resultado["paginas_sem_vendedor"])
        )


if __name__ == "__main__":
    caminho = (
        sys.argv[1]
        if len(sys.argv) > 1
        else str(PASTA_ENTRADA / "Acerto por Faturamento S 26-27.pdf")
    )

    analisar_pdf(caminho)
