# -*- coding: utf-8 -*-
"""
Gerador de Jogos Lotéricos — versão web (Streamlit)
Mega-Sena • Lotofácil • Quina

Usa o mesmo motor do aplicativo desktop (gerador_loterias.py), então os cálculos são idênticos.
Rodar localmente:   python -m streamlit run app_streamlit.py
"""
import inspect
import os
import shutil
import tempfile

import streamlit as st

import gerador_loterias as g

st.set_page_config(page_title="Gerador de Jogos Lotéricos", page_icon="🍀", layout="wide")

DADOS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dados")
OURO, OURO_TXT = "#f2b705", "#3d2e00"

# Parâmetro de largura total dos botões (o nome mudou entre versões do Streamlit)
LARGO = {"width": "stretch"} if "width" in inspect.signature(st.button).parameters else {"use_container_width": True}


# ----------------------------------------------------------------------------
# Acesso opcional por senha (defina `senha_app` em .streamlit/secrets.toml ou nos Secrets do Streamlit Cloud)
# ----------------------------------------------------------------------------
def _exige_senha():
    try:
        senha = st.secrets.get("senha_app", None)
    except Exception:
        senha = None
    if not senha or st.session_state.get("_autenticado"):
        return
    st.markdown("### 🔒 Acesso restrito")
    with st.form("login"):
        digitada = st.text_input("Senha", type="password")
        if st.form_submit_button("Entrar"):
            if digitada == str(senha):
                st.session_state["_autenticado"] = True
                st.rerun()
            else:
                st.error("Senha incorreta.")
    st.stop()


_exige_senha()


# ----------------------------------------------------------------------------
# Base de resultados
# ----------------------------------------------------------------------------
def _semear_do_repositorio(chave):
    """Junta o histórico que acompanha o repositório (dados/<jogo>.json) ao cache local."""
    snap = os.path.join(DADOS_DIR, f"{chave}.json")
    if not os.path.exists(snap):
        return
    try:
        import json
        with open(snap, "r", encoding="utf-8") as f:
            base = {d["concurso"]: d for d in json.load(f)}
        base.update({d["concurso"]: d for d in g.carregar_cache(chave)})
        g.salvar_cache(chave, sorted(base.values(), key=lambda d: d["concurso"]))
    except Exception:
        pass


@st.cache_data(ttl=6 * 3600, show_spinner="Atualizando resultados… (na primeira vez pode levar alguns minutos)")
def carregar_base(chave):
    _semear_do_repositorio(chave)
    logs = []
    try:
        draws = g.atualizar_base(chave, log=logs.append)
    except Exception as e:  # sem internet / API bloqueada: usa o que existir no cache
        return g.carregar_cache(chave), str(e)
    # o motor segue com o histórico salvo quando não consegue o último concurso; avisamos o usuário
    falhou = any(l.startswith("Não consegui o último") for l in logs)
    return draws, ("sem acesso à API da Caixa" if falhou else None)


def _flash(tipo, msg):
    st.session_state["_flash"] = (tipo, msg)


# ----------------------------------------------------------------------------
# Barra lateral
# ----------------------------------------------------------------------------
with st.sidebar:
    st.markdown("### 🍀 Gerador de Jogos")
    chave = st.radio("Jogo", list(g.JOGOS), format_func=lambda k: g.JOGOS[k]["nome"], key="chave")
    cfg = g.JOGOS[chave]
    draws, erro_base = carregar_base(chave)

    if draws:
        u = draws[-1]
        st.caption(f"Base: **{len(draws)}** concursos • último: **{u['concurso']}** ({u['data']})")
    if st.button("↻ Atualizar base de dados", **LARGO):
        carregar_base.clear()
        st.rerun()

    with st.expander("Importar histórico (plano B)"):
        st.caption("Se o servidor não conseguir baixar os resultados, envie a planilha de resultados da Caixa "
                   "(.xlsx) ou um .csv/.json com a lista de concursos.")
        up_h = st.file_uploader("Arquivo de histórico", type=["xlsx", "csv", "json"], key=f"up_hist_{chave}")
        if up_h is not None and st.button("Importar histórico", **LARGO):
            suf = os.path.splitext(up_h.name)[1]
            with tempfile.NamedTemporaryFile(suffix=suf, delete=False) as t:
                t.write(up_h.getvalue())
                caminho = t.name
            try:
                novos = g.ler_historico_arquivo(caminho, chave)
                g.mesclar_historico(chave, novos)
                carregar_base.clear()
                _flash("success", f"{len(novos)} concursos importados para {cfg['nome']}.")
                st.rerun()
            except Exception as e:
                st.error(str(e))
            finally:
                try:
                    os.remove(caminho)
                except OSError:
                    pass

    st.caption("Seus jogos ficam só nesta sessão do navegador. Ferramenta estatística: os sorteios são "
               "aleatórios. Jogue com responsabilidade.")


# ----------------------------------------------------------------------------
# Estilo (cores por jogo)
# ----------------------------------------------------------------------------
st.markdown(f"""<style>
:root{{--cor:{cfg['cor']};--clara:{cfg['clara']};--escura:{cfg['escura']}}}
.banner{{background:var(--cor);color:#fff;padding:14px 22px;border-radius:10px;margin-bottom:12px;display:flex;align-items:baseline;gap:14px;flex-wrap:wrap}}
.banner b{{font-size:28px}} .banner span{{opacity:.92;font-size:13px}}
.b{{display:inline-flex;align-items:center;justify-content:center;width:32px;height:32px;border-radius:50%;font-weight:700;font-size:13px;margin:2px 3px 2px 0;box-sizing:border-box}}
.b.sm{{width:28px;height:28px;font-size:12px}}
.b.cor{{background:var(--cor);color:#fff}} .b.ouro{{background:{OURO};color:{OURO_TXT}}}
.b.vazio{{background:#fff;color:#9ca3af;border:1px solid #d1d5db}}
.rk{{display:inline-flex;flex-direction:column;align-items:center;margin:0 4px 6px 0}} .rk small{{font-size:11px;color:#6b7280}}
.row{{display:flex;align-items:center;gap:12px;padding:6px 10px;border-radius:8px;border-left:4px solid transparent;flex-wrap:wrap}}
.row.alt{{background:#f9fafb}} .row.premiado{{background:#fff8e1;border-left-color:var(--cor)}}
.lbl{{font-weight:700;color:var(--escura);min-width:74px}}
.badge{{font-size:12px;font-weight:700;padding:3px 9px;border-radius:5px;background:#e5e7eb;color:#4b5563;min-width:50px;text-align:center}}
.premiado .badge{{background:var(--cor);color:#fff}}
.faixa{{font-weight:700;color:var(--escura)}}
.info{{font-size:12px;color:#6b7280;width:100%;padding-left:86px;margin-top:-2px}}
.aviso{{background:#fff8e1;border:1px solid {OURO};color:#7a5b00;border-radius:8px;padding:10px 14px;margin:8px 0}}
.chips{{display:flex;gap:8px;flex-wrap:wrap;margin:8px 0 6px}}
.chip{{background:#f3f4f6;border-radius:8px;padding:8px 16px;min-width:112px;text-align:center;color:#9ca3af}}
.chip b{{display:block;font-size:22px}} .chip small{{font-size:11px}}
.chip.on{{background:var(--cor);color:#fff}}
h4.sec{{color:var(--escura);margin:14px 0 6px;font-size:15px;letter-spacing:.3px}}
.stTabs [aria-selected="true"]{{color:var(--cor)!important}}
.stTabs [data-baseweb="tab-highlight"]{{background-color:var(--cor)!important}}
button[data-testid="stBaseButton-primary"]{{background-color:var(--cor)!important;border-color:var(--cor)!important;color:#fff!important}}
button[data-testid="stBaseButton-primary"]:hover{{background-color:var(--escura)!important;border-color:var(--escura)!important}}
</style>""", unsafe_allow_html=True)

st.markdown(f'<div class="banner"><b>{cfg["nome"]}</b><span>Gerador de Jogos Lotéricos • análise estatística por concurso</span></div>',
            unsafe_allow_html=True)

# Espaço fixo para avisos: se mensagens entrassem/saíssem direto acima das abas, o Streamlit
# trataria isso como mudança de layout e voltaria para a primeira aba.
avisos_topo = st.container()
flash = st.session_state.pop("_flash", None)
if flash:
    getattr(avisos_topo, flash[0])(flash[1])

if len(draws) < 30:
    st.error("Não consegui obter os resultados anteriores (mínimo de 30 concursos)."
             + (f"\n\n`{erro_base}`" if erro_base else ""))
    st.info("O servidor pode estar sem acesso à API da Caixa. Use **Importar histórico (plano B)** na barra "
            "lateral, enviando a planilha de resultados da Caixa.")
    st.stop()
if erro_base:
    avisos_topo.warning(f"Não foi possível atualizar os resultados agora ({erro_base}). Usando o histórico já "
                        f"salvo (último concurso: {draws[-1]['concurso']}).")


# ----------------------------------------------------------------------------
# Helpers de HTML
# ----------------------------------------------------------------------------
def bola(n, cls="cor", sm=False):
    return f'<span class="b {cls}{" sm" if sm else ""}">{n:02d}</span>'


def csv_bytes(texto):
    return ("﻿" + texto).encode("utf-8")


def enviar_para_conferir(chave_):
    r = st.session_state.get("res_g")
    if not r or r["chave"] != chave_:
        return
    st.session_state[f"txt_{chave_}"] = "\n".join(" ".join(f"{n:02d}" for n in j["dezenas"]) for j in r["jogos"])
    st.session_state[f"conc_c_{chave_}"] = int(r["concurso"])
    st.session_state.pop("conf", None)
    st.toast("Jogos enviados. Abra a aba Conferir.", icon="✅")


def importar_jogos(chave_):
    """Callback do uploader da aba Conferir: lê json/csv/txt e preenche a caixa de jogos."""
    up = st.session_state.get(f"up_j_{chave_}")
    if up is None:
        return
    suf = os.path.splitext(up.name)[1]
    with tempfile.NamedTemporaryFile(suffix=suf, delete=False) as t:
        t.write(up.getvalue())
        caminho = t.name
    try:
        jogos, avisos, meta = g.ler_jogos_arquivo(caminho, chave_)
        alvo = chave_
        if not jogos:  # talvez o arquivo seja de outra modalidade
            for k in g.JOGOS:
                if k != chave_:
                    j2, a2, m2 = g.ler_jogos_arquivo(caminho, k)
                    if j2:
                        jogos, avisos, meta, alvo = j2, a2, m2, k
                        break
        if meta.get("jogo") in g.JOGOS:
            alvo = meta["jogo"]
        if not jogos:
            _flash("error", "Nenhum jogo válido encontrado no arquivo. " + " ".join(avisos[:3]))
            return
        st.session_state[f"txt_{alvo}"] = "\n".join(" ".join(f"{n:02d}" for n in j) for j in jogos)
        if meta.get("concurso"):
            st.session_state[f"conc_c_{alvo}"] = int(meta["concurso"])
        if alvo != chave_:
            st.session_state["chave"] = alvo
        st.session_state.pop("conf", None)
        _flash("success", f"{len(jogos)} jogos importados de {up.name} ({g.JOGOS[alvo]['nome']}).")
    except Exception as e:
        _flash("error", f"Não consegui ler o arquivo: {e}")
    finally:
        try:
            os.remove(caminho)
        except OSError:
            pass


# ----------------------------------------------------------------------------
# Abas
# ----------------------------------------------------------------------------
ultimo = draws[-1]["concurso"]
# valores iniciais por jogo (os campos também são preenchidos por botões/importação, então usamos o estado)
for _k, _v in ((f"conc_g_{chave}", ultimo + 1), (f"qtd_{chave}", 10), (f"conc_c_{chave}", ultimo)):
    st.session_state.setdefault(_k, _v)
aba_g, aba_c = st.tabs(["★  Gerar jogos", "✔  Conferir jogos"])

# ============================ GERAR ============================
with aba_g:
    c1, c2 = st.columns(2)
    conc_g = c1.number_input("Número do concurso", min_value=1, step=1, key=f"conc_g_{chave}")
    qtd = c2.number_input("Quantidade de jogos", min_value=1, max_value=200, step=1, key=f"qtd_{chave}")
    with st.expander("Critérios (peso de 0 a 10)"):
        pesos = {k: st.slider(nome, 0, 10, int(cfg["pesos"][k]), key=f"peso_{chave}_{k}") for k, nome in g.CRITERIOS}

    if st.button("GERAR JOGOS", type="primary", key="btn_gerar", **LARGO):
        try:
            with st.spinner("Calculando…"):
                st.session_state["res_g"] = g.executar_geracao(chave, draws, int(conc_g), int(qtd), pesos)
        except Exception as e:
            st.error(str(e))

    res = st.session_state.get("res_g")
    if res and res["chave"] == chave:
        real = res["real"]
        rs = set(real) if real else set()
        m = res["meta"]
        st.markdown(f"#### {cfg['nome']} — concurso {res['concurso']}")
        if real:
            st.markdown('<div class="aviso"><b>Concurso já sorteado — TESTE RETROATIVO</b> (usa só dados anteriores a ele). '
                        'Resultado real:<br>' + "".join(bola(n, "ouro", True) for n in real) + "</div>", unsafe_allow_html=True)

        st.markdown('<h4 class="sec">MELHORES DEZENAS (ranking do modelo)</h4>', unsafe_allow_html=True)
        st.markdown("".join(f'<span class="rk">{bola(n)}<small>{s * 100:.0f}</small></span>' for n, s in res["ranking"]),
                    unsafe_allow_html=True)
        st.caption(f"Base: {m['n_hist']} concursos • mesmo final (…{m['final']}): {m['n_final']} concursos • "
                   f"soma aceita: {m['soma'][0]}–{m['soma'][1]} • ímpares: {', '.join(map(str, m['impares']))} • "
                   f"máx. sequência: {m['seq']} • repetidas do anterior: {', '.join(map(str, m['repetidas']))}")

        st.markdown('<h4 class="sec">JOGOS GERADOS</h4>', unsafe_allow_html=True)
        linhas = []
        for i, j in enumerate(res["jogos"], 1):
            balls = "".join(bola(n, "ouro" if n in rs else "cor", True) for n in j["dezenas"])
            info = (f"Σ {j['soma']} • {j['impares']} ímpares / {cfg['dezenas'] - j['impares']} pares • "
                    f"{j['repetidas']} repetidas do anterior • pontuação {j['score'] * 100:.0f}")
            badge = f'<span class="badge">{j["acertos"]} ac.</span>' if "acertos" in j else ""
            linhas.append(f'<div class="row{" alt" if i % 2 == 0 else ""}"><span class="lbl">Jogo {i:02d}</span>{badge}'
                          f'<span>{balls}</span><div class="info">{info}</div></div>')
        st.markdown("".join(linhas), unsafe_allow_html=True)

        d1, d2, d3 = st.columns(3)
        d1.download_button("⬇ Baixar TXT", g.texto_geracao(res), file_name=f"{chave}_{res['concurso']}.txt",
                           mime="text/plain", **LARGO)
        d2.download_button("⬇ Baixar CSV (Excel)", csv_bytes(g.texto_geracao(res, csv=True)),
                           file_name=f"{chave}_{res['concurso']}.csv", mime="text/csv", **LARGO)
        d3.button("✔ Enviar para Conferir", on_click=enviar_para_conferir, args=(chave,), **LARGO)

# ============================ CONFERIR ============================
with aba_c:
    c1, c2 = st.columns([1, 2])
    conc_c = c1.number_input("Número do concurso", min_value=1, step=1, key=f"conc_c_{chave}")
    res_txt = c2.text_input("Resultado sorteado (deixe em branco para buscar o resultado oficial)",
                            key=f"res_{chave}", placeholder="ex.: " + " ".join(f"{n:02d}" for n in range(1, cfg["dezenas"] + 1)))
    st.file_uploader("Importar meus jogos (json, csv ou txt)", type=["json", "csv", "txt"], key=f"up_j_{chave}",
                     on_change=importar_jogos, args=(chave,))
    txt = st.text_area("Meus jogos (um por linha, qualquer separador)", height=220, key=f"txt_{chave}",
                       placeholder="01 03 04 06 07 08 10 11 12 14 17 18 22 23 24")
    jogos_ok, avisos = g.parse_jogos(txt, chave)
    st.caption(f"{len(jogos_ok)} jogo(s) válido(s) para {cfg['nome']} ({cfg['dezenas']} dezenas por jogo)")
    for av in avisos[:6]:
        st.warning(av)

    if st.button("CONFERIR JOGOS", type="primary", key="btn_conferir", **LARGO):
        sorteadas, erro = g.parse_dezenas_sorteadas(res_txt, chave)
        origem = "dezenas informadas por você"
        if not jogos_ok:
            st.error(f"Nenhum jogo válido para {cfg['nome']}.")
        elif erro:
            st.error(erro)
        else:
            if sorteadas is None:
                with st.spinner(f"Buscando o resultado do concurso {int(conc_c)}…"):
                    sorteio, e = g.buscar_resultado(chave, int(conc_c), draws)
                if sorteio:
                    sorteadas, origem = sorteio["dezenas"], f"resultado oficial, {sorteio['data']}"
                else:
                    st.error(e + " Você também pode digitar as dezenas sorteadas no campo acima.")
            if sorteadas:
                conf = g.conferir_jogos(jogos_ok, sorteadas, chave)
                conf.update(origem=origem, avisos=avisos, concurso=int(conc_c))
                st.session_state["conf"] = conf

    conf = st.session_state.get("conf")
    if conf and conf["chave"] == chave:
        st.markdown(f"#### {cfg['nome']} — conferência do concurso {conf['concurso']}")
        st.markdown(f'<h4 class="sec">DEZENAS SORTEADAS ({conf["origem"]})</h4>'
                    + "".join(bola(n, "ouro") for n in conf["sorteadas"]), unsafe_allow_html=True)
        st.markdown(f"**{conf['total']}** jogos conferidos • **{conf['premiados']}** premiado(s) • "
                    f"melhor resultado: **{conf['melhor']}** acertos")
        st.markdown('<div class="chips">' + "".join(
            f'<div class="chip{" on" if q else ""}"><b>{q}</b><small>{nome}</small></div>'
            for nome, q in conf["por_faixa"].items()) + "</div>", unsafe_allow_html=True)
        st.caption("Distribuição — " + ", ".join(f"{a} acertos: {q}" for a, q in
                                                  sorted(conf["distribuicao"].items(), reverse=True)))

        so_prem = st.checkbox("Mostrar só premiados", key="so_prem")
        itens = [x for x in conf["itens"] if x["faixa"]] if so_prem else conf["itens"]
        st.markdown('<h4 class="sec">JOGOS (do maior para o menor número de acertos)</h4>', unsafe_allow_html=True)
        if not itens:
            st.info("Nenhum jogo premiado neste concurso.")
        rs = set(conf["sorteadas"])
        linhas = []
        for it in itens:
            prem = bool(it["faixa"])
            balls = "".join(bola(n, "ouro" if n in rs else "vazio", True) for n in it["dezenas"])
            faixa = f'<span class="faixa">{it["faixa"]}</span>' if prem else ""
            cls = " premiado" if prem else (" alt" if it["numero"] % 2 == 0 else "")
            linhas.append(f'<div class="row{cls}"><span class="lbl">Jogo {it["numero"]:03d}</span>'
                          f'<span class="badge">{it["acertos"]} ac.</span><span>{balls}</span>{faixa}</div>')
        st.markdown("".join(linhas), unsafe_allow_html=True)

        e1, e2 = st.columns(2)
        e1.download_button("⬇ Baixar conferência (TXT)", g.texto_conferencia(conf, conf["concurso"], so_prem),
                           file_name=f"conferencia_{chave}_{conf['concurso']}.txt", mime="text/plain", **LARGO)
        e2.download_button("⬇ Baixar conferência (CSV)", csv_bytes(g.texto_conferencia(conf, conf["concurso"], so_prem, csv=True)),
                           file_name=f"conferencia_{chave}_{conf['concurso']}.csv", mime="text/csv", **LARGO)
