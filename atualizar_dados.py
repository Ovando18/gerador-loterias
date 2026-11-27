# -*- coding: utf-8 -*-
"""
Gera/atualiza o histórico de resultados que acompanha o repositório (pasta dados/).

Uso manual (no seu computador, com internet):
    python atualizar_dados.py
    git add dados && git commit -m "Atualiza resultados" && git push

Também é executado todo dia pelo GitHub Actions (.github/workflows/atualizar-dados.yml).

Regras de segurança:
- parte do que já existe em dados/ e baixa só os concursos novos;
- nunca sobrescreve o arquivo com menos concursos do que ele já tinha;
- se não conseguir falar com a API da Caixa, termina com erro (código 1) e NÃO altera nada,
  para a falha ficar visível no GitHub em vez de passar como "tudo certo" com dados velhos.
"""
import json
import os
import sys

import gerador_loterias as g

PASTA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dados")


def _ler(arquivo):
    if not os.path.exists(arquivo):
        return []
    with open(arquivo, "r", encoding="utf-8") as f:
        return json.load(f)


def atualizar(chave, pasta=PASTA):
    """Atualiza dados/<chave>.json. Retorna (ok, mensagem)."""
    arquivo = os.path.join(pasta, f"{chave}.json")
    antigos = _ler(arquivo)
    if antigos:
        g.mesclar_historico(chave, antigos)   # baixa só o que falta

    logs = []
    try:
        draws = g.atualizar_base(chave, log=lambda t: (logs.append(t), print("   ", t)))
    except Exception as e:
        return False, f"falhou: {e}"
    if any(l.startswith("Não consegui o último") for l in logs):
        return False, "sem acesso à API da Caixa (arquivo mantido como estava)"
    if len(draws) < len(antigos):
        return False, f"a base nova ({len(draws)}) ficou menor que a anterior ({len(antigos)}); arquivo mantido"

    os.makedirs(pasta, exist_ok=True)
    novo = json.dumps(draws, ensure_ascii=False, separators=(",", ":"))
    if not antigos or json.dumps(antigos, ensure_ascii=False, separators=(",", ":")) != novo:
        with open(arquivo, "w", encoding="utf-8") as f:
            f.write(novo)
    sem = [l for l in logs if l.startswith("Atenção:")]
    if sem:
        print(f"::warning::{g.JOGOS[chave]['nome']}: {sem[0]}")
    return True, f"{len(draws)} concursos (último: {draws[-1]['concurso']}), {len(draws) - len(antigos)} novo(s)"


def main(pasta=PASTA):
    falhas = 0
    for chave, cfg in g.JOGOS.items():
        print(f"{cfg['nome']}: atualizando…")
        ok, msg = atualizar(chave, pasta)
        print(f"   {'OK' if ok else 'ERRO'}: {msg}")
        if not ok:
            print(f"::error::{cfg['nome']}: {msg}")
            falhas += 1
    return falhas


if __name__ == "__main__":
    sys.exit(1 if main() else 0)
