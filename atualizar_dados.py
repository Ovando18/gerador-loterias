# -*- coding: utf-8 -*-
"""
Gera/atualiza o histórico de resultados que acompanha o repositório (pasta dados/).

Rode no seu computador (com internet), depois envie a pasta dados/ para o GitHub:
    python atualizar_dados.py
    git add dados && git commit -m "Atualiza resultados" && git push

Assim o app publicado no Streamlit já nasce com o histórico e só precisa baixar os concursos novos.
"""
import json
import os

import gerador_loterias as g

PASTA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dados")


def main():
    os.makedirs(PASTA, exist_ok=True)
    for chave, cfg in g.JOGOS.items():
        print(f"{cfg['nome']}: atualizando…")
        try:
            draws = g.atualizar_base(chave, log=lambda t: print("   ", t))
        except Exception as e:
            print(f"   FALHOU: {e}")
            continue
        with open(os.path.join(PASTA, f"{chave}.json"), "w", encoding="utf-8") as f:
            json.dump(draws, f, ensure_ascii=False, separators=(",", ":"))
        print(f"   {len(draws)} concursos (último: {draws[-1]['concurso']}) -> dados/{chave}.json")


if __name__ == "__main__":
    main()
