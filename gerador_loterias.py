# -*- coding: utf-8 -*-
"""
Gerador de Jogos Lotéricos - Mega-Sena, Lotofácil e Quina
---------------------------------------------------------
- Baixa os resultados oficiais (API da Caixa) e guarda em cache local.
- Calcula uma pontuação para cada dezena combinando 5 critérios estatísticos.
- Gera jogos por amostragem ponderada + filtros de perfil histórico
  (soma, pares/ímpares, sequências, repetição do concurso anterior).
- Se o concurso informado já foi sorteado, faz um "teste retroativo"
  usando só os dados anteriores a ele e mostra os acertos.

Para virar .exe: execute build_exe.bat (Windows) ou veja o LEIA-ME.txt
"""
import json
import math
import os
import queue
import random
import ssl
import sys
import threading
import time
import urllib.request
import urllib.error
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

APP_NAME = "Gerador de Jogos Lotéricos"
APP_VERSION = "1.0"

# ----------------------------------------------------------------------------
# CONFIGURAÇÃO DOS JOGOS
# ----------------------------------------------------------------------------
JOGOS = {
    "megasena": {
        "nome": "Mega-Sena", "universo": 60, "dezenas": 6,
        "cor": "#209869", "escura": "#146b4a", "clara": "#e3f4ec",
        "top": 18, "max_comum": 3, "api": "megasena", "hist_max": 3000,
        "pesos": {"freq_total": 3, "freq_recente": 3, "atraso": 2, "mesmo_final": 3, "repeticao": 1},
    },
    "lotofacil": {
        "nome": "Lotofácil", "universo": 25, "dezenas": 15,
        "cor": "#930089", "escura": "#6a0062", "clara": "#f6e3f4",
        "top": 20, "max_comum": 12, "api": "lotofacil", "hist_max": 3000,
        "pesos": {"freq_total": 3, "freq_recente": 3, "atraso": 1, "mesmo_final": 2, "repeticao": 4},
    },
    "quina": {
        "nome": "Quina", "universo": 80, "dezenas": 5,
        "cor": "#2e3192", "escura": "#1d1f66", "clara": "#e6e7f6",
        "top": 20, "max_comum": 2, "api": "quina", "hist_max": 3000,
        "pesos": {"freq_total": 3, "freq_recente": 3, "atraso": 2, "mesmo_final": 3, "repeticao": 1},
    },
}

CRITERIOS = [
    ("freq_total", "Frequência histórica"),
    ("freq_recente", "Frequência recente (100 últimos)"),
    ("atraso", "Atraso (dezenas há mais tempo sem sair)"),
    ("mesmo_final", "Concursos com o mesmo final"),
    ("repeticao", "Repetição do concurso anterior"),
]

CAIXA_URL = "https://servicebus2.caixa.gov.br/portaldeloterias/api/{api}"
GUIDI_URL = "https://api.guidi.dev.br/loteria/{api}"
BULK_URL = "https://loteriascaixa-api.herokuapp.com/api/{api}"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
CACHE_DIR = os.path.join(os.path.expanduser("~"), ".gerador_loterias")


# ----------------------------------------------------------------------------
# DADOS: download + cache
# ----------------------------------------------------------------------------
def http_json(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except (ssl.SSLError, urllib.error.URLError) as e:
        reason = getattr(e, "reason", e)
        if isinstance(reason, ssl.SSLError) or isinstance(e, ssl.SSLError):
            # Algumas redes/PCs corporativos têm problema de certificado.
            # Os dados são públicos (resultados de loteria), então tentamos sem verificação.
            ctx = ssl._create_unverified_context()
            with urllib.request.urlopen(req, timeout=timeout, context=ctx) as r:
                return json.loads(r.read().decode("utf-8"))
        raise


def parse_sorteio(d):
    """Aceita o formato da API da Caixa e o da API espelho."""
    try:
        num = d.get("concurso", d.get("numero"))
        dez = d.get("dezenas", d.get("listaDezenas"))
        if num is None or not dez:
            return None
        return {
            "concurso": int(num),
            "data": d.get("data", d.get("dataApuracao", "")) or "",
            "dezenas": sorted(int(x) for x in dez),
        }
    except Exception:
        return None


def _cache_path(chave):
    return os.path.join(CACHE_DIR, f"{chave}.json")


def carregar_cache(chave):
    try:
        with open(_cache_path(chave), "r", encoding="utf-8") as f:
            return sorted(json.load(f), key=lambda d: d["concurso"])
    except Exception:
        return []


def salvar_cache(chave, draws):
    os.makedirs(CACHE_DIR, exist_ok=True)
    with open(_cache_path(chave), "w", encoding="utf-8") as f:
        json.dump(draws, f, ensure_ascii=False)


def _buscar(api, sufixo):
    """Tenta a API da Caixa e, se falhar, uma segunda fonte. Retorna (sorteio, erro)."""
    erro = None
    for tpl in (CAIXA_URL, GUIDI_URL):
        try:
            p = parse_sorteio(http_json(tpl.format(api=api) + sufixo))
            if p:
                return p, None
        except Exception as e:
            erro = e
    return None, erro


def atualizar_base(chave, log=print):
    cfg = JOGOS[chave]
    draws = {d["concurso"]: d for d in carregar_cache(chave)}

    ultimo = None
    u, erro = _buscar(cfg["api"], "/ultimo")
    if not u:
        u, erro = _buscar(cfg["api"], "")
    if u:
        ultimo = u["concurso"]
        draws[ultimo] = u
    else:
        log(f"Não consegui o último concurso ({type(erro).__name__ if erro else 'sem resposta'}).")

    # Janela que queremos ter na base: os últimos hist_max concursos
    ini = max(1, ultimo - cfg["hist_max"] + 1) if ultimo else 1
    faltantes = [n for n in range(ini, (ultimo or 0) + 1) if n not in draws]

    # Muita coisa faltando -> tenta baixar o histórico inteiro de uma vez
    if ultimo is None or len(faltantes) > 300:
        try:
            log("Baixando histórico completo (fonte espelho)...")
            lista = http_json(BULK_URL.format(api=cfg["api"]), timeout=60)
            for item in lista:
                p = parse_sorteio(item)
                if p:
                    draws[p["concurso"]] = p
            if ultimo is None and draws:
                ultimo = max(draws)
        except Exception as e:
            log(f"Fonte espelho indisponível ({type(e).__name__}).")
        if ultimo:
            ini = max(1, ultimo - cfg["hist_max"] + 1)
            faltantes = [n for n in range(ini, ultimo + 1) if n not in draws]

    falhas = {"n": 0, "erro": None}
    if faltantes:
        feitos = {"n": 0}

        def baixar(n):
            for t in range(3):
                p, e = _buscar(cfg["api"], f"/{n}")
                if p:
                    return p
                falhas["erro"] = e
                time.sleep(0.5 * (t + 1))
            falhas["n"] += 1
            return None

        with ThreadPoolExecutor(max_workers=6) as ex:
            for p in ex.map(baixar, faltantes):
                feitos["n"] += 1
                if p:
                    draws[p["concurso"]] = p
                if feitos["n"] % 25 == 0:
                    log(f"Baixando concursos... {feitos['n']}/{len(faltantes)}")

    if draws:
        salvar_cache(chave, sorted(draws.values(), key=lambda d: d["concurso"]))
    if len(draws) < 30:
        det = f" Último erro: {type(falhas['erro']).__name__}: {falhas['erro']}" if falhas["erro"] else ""
        raise RuntimeError(f"Só consegui {len(draws)} concurso(s) (precisa de pelo menos 30). "
                           f"Provável bloqueio de rede/firewall.{det}")
    if falhas["n"]:
        log(f"Atenção: {falhas['n']} concursos não baixaram; clique em Atualizar de novo para completar.")
    return sorted(draws.values(), key=lambda d: d["concurso"])


# ----------------------------------------------------------------------------
# MOTOR ESTATÍSTICO
# ----------------------------------------------------------------------------
def minmax(v):
    lo, hi = min(v), max(v)
    if hi - lo < 1e-12:
        return [0.5] * len(v)
    return [(x - lo) / (hi - lo) for x in v]


def pct(sorted_vals, p):
    k = (len(sorted_vals) - 1) * p
    f = int(math.floor(k))
    c = min(f + 1, len(sorted_vals) - 1)
    return sorted_vals[f] + (sorted_vals[c] - sorted_vals[f]) * (k - f)


def max_sequencia(nums):
    melhor = corrente = 1
    for a, b in zip(nums, nums[1:]):
        corrente = corrente + 1 if b == a + 1 else 1
        melhor = max(melhor, corrente)
    return melhor


class Motor:
    def __init__(self, chave, draws, concurso_alvo, pesos, janela=100):
        self.cfg = JOGOS[chave]
        self.N = self.cfg["universo"]
        self.K = self.cfg["dezenas"]
        self.alvo = concurso_alvo
        self.pesos = pesos
        self.hist = [d for d in draws if d["concurso"] < concurso_alvo]
        if len(self.hist) < 30:
            raise ValueError("Poucos concursos anteriores na base (mínimo 30). Atualize a base de dados.")
        self._componentes(janela)
        self._perfil()

    # --- pontuação por dezena -------------------------------------------------
    def _componentes(self, janela):
        h, N = self.hist, self.N
        nums = range(1, N + 1)

        cont = Counter(n for d in h for n in d["dezenas"])
        f_total = [cont.get(i, 0) / len(h) for i in nums]

        rec = h[-janela:]
        cr = Counter(n for d in rec for n in d["dezenas"])
        f_rec = [cr.get(i, 0) / len(rec) for i in nums]

        ultimo_idx = {}
        for idx, d in enumerate(h):
            for n in d["dezenas"]:
                ultimo_idx[n] = idx
        atraso = [len(h) - 1 - ultimo_idx[i] if i in ultimo_idx else len(h) for i in nums]

        self.final = self.alvo % 10
        hf = [d for d in h if d["concurso"] % 10 == self.final]
        cf = Counter(n for d in hf for n in d["dezenas"])
        f_final = [cf.get(i, 0) / max(1, len(hf)) for i in nums]
        self.n_mesmo_final = len(hf)

        self.ultimo_sorteio = h[-1]
        ult = set(self.ultimo_sorteio["dezenas"])
        repet = [1.0 if i in ult else 0.0 for i in nums]

        self.comps = {
            "freq_total": minmax(f_total),
            "freq_recente": minmax(f_rec),
            "atraso": minmax(atraso),
            "mesmo_final": minmax(f_final),
            "repeticao": repet,
        }
        tot = sum(max(0, self.pesos.get(k, 0)) for k in self.comps)
        if tot <= 0:
            self.scores = [0.5] * N
        else:
            self.scores = [
                sum(max(0, self.pesos.get(k, 0)) * self.comps[k][i] for k in self.comps) / tot
                for i in range(N)
            ]

    # --- perfil estrutural dos sorteios históricos ----------------------------
    def _perfil(self):
        h = self.hist
        somas = sorted(sum(d["dezenas"]) for d in h)
        self.soma_lo, self.soma_hi = pct(somas, 0.05), pct(somas, 0.95)

        imp = Counter(sum(1 for n in d["dezenas"] if n % 2) for d in h)
        self.impares_ok = {k for k, c in imp.items() if c / len(h) >= 0.05}

        runs = sorted(max_sequencia(d["dezenas"]) for d in h)
        self.run_max = int(math.ceil(pct(runs, 0.97)))

        rep = Counter(len(set(h[i]["dezenas"]) & set(h[i - 1]["dezenas"])) for i in range(1, len(h)))
        tot = max(1, sum(rep.values()))
        self.rep_ok = {k for k, c in rep.items() if c / tot >= 0.05}

    def _passa_filtros(self, nums, ult):
        s = sum(nums)
        if not (self.soma_lo <= s <= self.soma_hi):
            return False
        if sum(1 for n in nums if n % 2) not in self.impares_ok:
            return False
        if max_sequencia(nums) > self.run_max:
            return False
        if self.rep_ok and len(set(nums) & ult) not in self.rep_ok:
            return False
        return True

    # --- geração ---------------------------------------------------------------
    def ranking(self):
        pares = sorted(((i + 1, s) for i, s in enumerate(self.scores)), key=lambda x: -x[1])
        return pares[: self.cfg["top"]]

    def gerar(self, qtd, rng=None):
        rng = rng or random.Random()
        N, K = self.N, self.K
        w = [(0.1 + s) ** 2 for s in self.scores]
        ult = set(self.ultimo_sorteio["dezenas"])
        tentativas = min(20000, max(4000, qtd * 400))

        pool_ok, pool_resto, vistos = [], [], set()
        for _ in range(tentativas):
            # amostragem ponderada sem reposição (Efraimidis-Spirakis)
            idx = sorted(range(N), key=lambda i: rng.random() ** (1.0 / w[i]), reverse=True)[:K]
            nums = tuple(sorted(i + 1 for i in idx))
            if nums in vistos:
                continue
            vistos.add(nums)
            q = sum(self.scores[n - 1] for n in nums) / K
            (pool_ok if self._passa_filtros(nums, ult) else pool_resto).append((q, nums))

        pool_ok.sort(key=lambda x: -x[0])
        pool_resto.sort(key=lambda x: -x[0])
        pool = pool_ok[:4000]
        if len(pool) < qtd * 3:
            pool = pool + pool_resto[: qtd * 50]

        escolhidos, conjuntos = [], []
        limite = self.cfg["max_comum"]
        while len(escolhidos) < qtd and limite <= K:
            for q, nums in pool:
                s = set(nums)
                if nums in {e[1] for e in escolhidos}:
                    continue
                if all(len(s & c) <= limite for c in conjuntos):
                    escolhidos.append((q, nums))
                    conjuntos.append(s)
                    if len(escolhidos) >= qtd:
                        break
            limite += 1

        jogos = []
        for q, nums in escolhidos:
            jogos.append({
                "dezenas": list(nums),
                "score": q,
                "soma": sum(nums),
                "impares": sum(1 for n in nums if n % 2),
                "repetidas": len(set(nums) & ult),
            })
        return jogos


def executar_geracao(chave, draws, concurso, qtd, pesos):
    motor = Motor(chave, draws, concurso, pesos)
    jogos = motor.gerar(qtd)
    real = next((d for d in draws if d["concurso"] == concurso), None)
    if real:
        rs = set(real["dezenas"])
        for j in jogos:
            j["acertos"] = len(rs & set(j["dezenas"]))
    return {
        "chave": chave, "concurso": concurso, "jogos": jogos,
        "ranking": motor.ranking(),
        "real": real["dezenas"] if real else None,
        "meta": {
            "n_hist": len(motor.hist), "final": motor.final, "n_final": motor.n_mesmo_final,
            "soma": (int(motor.soma_lo), int(motor.soma_hi)),
            "impares": sorted(motor.impares_ok), "seq": motor.run_max,
            "repetidas": sorted(motor.rep_ok),
        },
        "gerado_em": datetime.now(),
    }


# ----------------------------------------------------------------------------
# INTERFACE
# ----------------------------------------------------------------------------
def rodar_gui():
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    try:  # nitidez em telas de alta resolução no Windows
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass

    BG, CARD, TXT, CINZA = "#f2f4f7", "#ffffff", "#1f2937", "#6b7280"
    FONTE = "Segoe UI"

    class App(tk.Tk):
        def __init__(self):
            super().__init__()
            self.title(f"{APP_NAME} v{APP_VERSION}")
            self.geometry("1200x800")
            self.minsize(1020, 660)
            self.configure(bg=BG)

            self.chave = "megasena"
            self.bases = {k: carregar_cache(k) for k in JOGOS}
            self.fila = queue.Queue()
            self.tarefas = 0
            self.atualizadas = set()
            self.atualizando = set()
            self.resultado = None
            self.pesos_vars = {}

            self._montar()
            self._trocar_jogo("megasena")
            self.after(120, self._poll)

        # ---------- construção da tela ----------
        def _montar(self):
            self.header = tk.Frame(self, height=74)
            self.header.pack(fill="x")
            self.header.pack_propagate(False)
            self.lbl_titulo = tk.Label(self.header, text="", font=(FONTE, 22, "bold"), fg="white")
            self.lbl_titulo.pack(side="left", padx=24)
            self.lbl_sub = tk.Label(self.header, text=f"{APP_NAME}  •  análise estatística por concurso",
                                    font=(FONTE, 10), fg="white")
            self.lbl_sub.pack(side="left", pady=(14, 0))

            corpo = tk.Frame(self, bg=BG)
            corpo.pack(fill="both", expand=True, padx=14, pady=12)

            # painel esquerdo
            esq = tk.Frame(corpo, bg=CARD, width=340)
            esq.pack(side="left", fill="y", padx=(0, 12))
            esq.pack_propagate(False)
            pad = {"padx": 16}

            tk.Label(esq, text="JOGO", font=(FONTE, 9, "bold"), fg=CINZA, bg=CARD).pack(anchor="w", pady=(8, 3), **pad)
            self.btns_jogo = {}
            linha = tk.Frame(esq, bg=CARD)
            linha.pack(fill="x", **pad)
            for k, cfg in JOGOS.items():
                b = tk.Button(linha, text=cfg["nome"], font=(FONTE, 10, "bold"), bd=0, cursor="hand2",
                              padx=6, pady=8, command=lambda kk=k: self._trocar_jogo(kk))
                b.pack(side="left", expand=True, fill="x", padx=2)
                self.btns_jogo[k] = b

            tk.Label(esq, text="NÚMERO DO CONCURSO", font=(FONTE, 9, "bold"), fg=CINZA, bg=CARD).pack(anchor="w", pady=(8, 3), **pad)
            lc = tk.Frame(esq, bg=CARD)
            lc.pack(fill="x", **pad)
            self.ent_conc = tk.Entry(lc, font=(FONTE, 15, "bold"), relief="solid", bd=1, justify="center")
            self.ent_conc.pack(side="left", fill="x", expand=True, ipady=4)
            self.btn_prox = tk.Button(lc, text="Próximo", font=(FONTE, 9), bd=0, cursor="hand2",
                                      command=self._set_conc_padrao)
            self.btn_prox.pack(side="left", padx=(8, 0), ipady=6, ipadx=6)

            tk.Label(esq, text="QUANTIDADE DE JOGOS", font=(FONTE, 9, "bold"), fg=CINZA, bg=CARD).pack(anchor="w", pady=(8, 3), **pad)
            self.spin = tk.Spinbox(esq, from_=1, to=200, font=(FONTE, 14, "bold"), justify="center",
                                   relief="solid", bd=1)
            self.spin.delete(0, "end")
            self.spin.insert(0, "10")
            self.spin.pack(fill="x", ipady=4, **pad)

            tk.Label(esq, text="CRITÉRIOS  (peso de 0 a 10)", font=(FONTE, 9, "bold"), fg=CINZA, bg=CARD).pack(anchor="w", pady=(10, 0), **pad)
            self.escalas = {}
            for k, nome in CRITERIOS:
                var = tk.DoubleVar(value=0)
                self.pesos_vars[k] = var
                tk.Label(esq, text=nome, font=(FONTE, 9), fg=TXT, bg=CARD).pack(anchor="w", pady=(2, 0), **pad)
                sc = tk.Scale(esq, from_=0, to=10, orient="horizontal", variable=var, showvalue=True,
                              length=300, bd=0, highlightthickness=0, bg=CARD, font=(FONTE, 7), sliderlength=16, width=10)
                sc.pack(fill="x", **pad)
                self.escalas[k] = sc

            self.btn_gerar = tk.Button(esq, text="GERAR JOGOS", font=(FONTE, 13, "bold"), bd=0, fg="white",
                                       cursor="hand2", pady=9, command=self._gerar)
            self.btn_gerar.pack(fill="x", pady=(10, 5), **pad)
            self.btn_atual = tk.Button(esq, text="↻  Atualizar base de dados", font=(FONTE, 10), bd=0,
                                       cursor="hand2", pady=5, command=lambda: self._atualizar(self.chave, forcar=True))
            self.btn_atual.pack(fill="x", **pad)

            self.lbl_base = tk.Label(esq, text="", font=(FONTE, 8), fg=CINZA, bg=CARD, justify="left", wraplength=300)
            self.lbl_base.pack(anchor="w", pady=(6, 6), **pad)

            # painel direito
            dir_ = tk.Frame(corpo, bg=CARD)
            dir_.pack(side="left", fill="both", expand=True)
            barra = tk.Frame(dir_, bg=CARD)
            barra.pack(fill="x", padx=14, pady=(10, 0))
            self.lbl_res = tk.Label(barra, text="Resultado", font=(FONTE, 12, "bold"), fg=TXT, bg=CARD)
            self.lbl_res.pack(side="left")
            self.btn_salvar = tk.Button(barra, text="Salvar…", font=(FONTE, 9), bd=0, cursor="hand2",
                                        command=self._salvar, padx=10, pady=4)
            self.btn_salvar.pack(side="right")
            self.btn_copiar = tk.Button(barra, text="Copiar", font=(FONTE, 9), bd=0, cursor="hand2",
                                        command=self._copiar, padx=10, pady=4)
            self.btn_copiar.pack(side="right", padx=6)

            quadro = tk.Frame(dir_, bg=CARD)
            quadro.pack(fill="both", expand=True, padx=6, pady=6)
            self.canvas = tk.Canvas(quadro, bg=CARD, highlightthickness=0)
            sb = ttk.Scrollbar(quadro, orient="vertical", command=self.canvas.yview)
            self.canvas.configure(yscrollcommand=sb.set)
            sb.pack(side="right", fill="y")
            self.canvas.pack(side="left", fill="both", expand=True)
            self.canvas.bind("<Enter>", lambda e: self._bind_scroll(True))
            self.canvas.bind("<Leave>", lambda e: self._bind_scroll(False))
            self.canvas.bind("<Configure>", lambda e: self._redesenhar())

            rodape = tk.Frame(self, bg=BG)
            rodape.pack(fill="x", padx=14, pady=(0, 8))
            self.status = tk.StringVar(value="Pronto.")
            tk.Label(rodape, textvariable=self.status, font=(FONTE, 9), fg=CINZA, bg=BG).pack(side="left")
            self.prog = ttk.Progressbar(rodape, mode="indeterminate", length=160)
            tk.Label(rodape, text="Ferramenta estatística: os sorteios são aleatórios. Jogue com responsabilidade.",
                     font=(FONTE, 8), fg=CINZA, bg=BG).pack(side="right")

        # ---------- scroll ----------
        def _bind_scroll(self, on):
            if on:
                self.bind_all("<MouseWheel>", self._wheel)
                self.bind_all("<Button-4>", lambda e: self.canvas.yview_scroll(-2, "units"))
                self.bind_all("<Button-5>", lambda e: self.canvas.yview_scroll(2, "units"))
            else:
                self.unbind_all("<MouseWheel>")
                self.unbind_all("<Button-4>")
                self.unbind_all("<Button-5>")

        def _wheel(self, e):
            self.canvas.yview_scroll(int(-e.delta / 120) * 2, "units")

        # ---------- estado ----------
        def _cfg(self):
            return JOGOS[self.chave]

        def _trocar_jogo(self, chave):
            self.chave = chave
            cfg = self._cfg()
            self.header.configure(bg=cfg["cor"])
            self.lbl_titulo.configure(text=cfg["nome"], bg=cfg["cor"])
            self.lbl_sub.configure(bg=cfg["cor"])
            for k, b in self.btns_jogo.items():
                c = JOGOS[k]
                if k == chave:
                    b.configure(bg=c["cor"], fg="white", activebackground=c["escura"], activeforeground="white")
                else:
                    b.configure(bg=c["clara"], fg=c["cor"], activebackground=c["clara"], activeforeground=c["escura"])
            self.btn_gerar.configure(bg=cfg["cor"], activebackground=cfg["escura"], activeforeground="white")
            self.btn_atual.configure(bg=cfg["clara"], fg=cfg["escura"], activebackground=cfg["clara"])
            self.btn_prox.configure(bg=cfg["clara"], fg=cfg["escura"], activebackground=cfg["clara"])
            for b in (self.btn_copiar, self.btn_salvar):
                b.configure(bg=cfg["clara"], fg=cfg["escura"], activebackground=cfg["clara"])
            for k, sc in self.escalas.items():
                sc.configure(troughcolor=cfg["clara"], activebackground=cfg["cor"])
                self.pesos_vars[k].set(cfg["pesos"][k])
            self._set_conc_padrao()
            self._info_base()
            self.resultado = None
            self._redesenhar()
            if chave not in self.atualizadas:
                self._atualizar(chave)

        def _ultimo(self):
            b = self.bases.get(self.chave) or []
            return b[-1] if b else None

        def _set_conc_padrao(self):
            u = self._ultimo()
            self.ent_conc.delete(0, "end")
            self.ent_conc.insert(0, str(u["concurso"] + 1) if u else "")

        def _info_base(self):
            b = self.bases.get(self.chave) or []
            if not b:
                self.lbl_base.configure(text="Base vazia. Clique em “Atualizar base de dados” (precisa de internet).")
                return
            u = b[-1]
            self.lbl_base.configure(
                text=f"Base local: {len(b)} concursos\nÚltimo: {u['concurso']} ({u['data']})\n"
                     f"Dados salvos em: {CACHE_DIR}")

        def _ocupado(self, delta):
            self.tarefas = max(0, self.tarefas + delta)
            if self.tarefas > 0:
                self.prog.pack(side="left", padx=10)
                self.prog.start(12)
            else:
                self.prog.stop()
                self.prog.pack_forget()

        # ---------- atualização da base ----------
        def _atualizar(self, chave, forcar=False):
            if chave in self.atualizando:
                return
            self.atualizando.add(chave)
            self._ocupado(+1)
            self.status.set(f"Atualizando resultados da {JOGOS[chave]['nome']}...")

            def trabalho():
                try:
                    d = atualizar_base(chave, log=lambda t: self.fila.put(("status", t)))
                    self.fila.put(("base", chave, d))
                except Exception as e:
                    self.fila.put(("erro_base", chave, str(e)))

            threading.Thread(target=trabalho, daemon=True).start()

        # ---------- geração ----------
        def _gerar(self):
            try:
                concurso = int(self.ent_conc.get().strip())
                qtd = int(self.spin.get().strip())
                if concurso < 1 or not (1 <= qtd <= 200):
                    raise ValueError
            except ValueError:
                messagebox.showwarning("Dados inválidos", "Informe um concurso válido e uma quantidade entre 1 e 200.")
                return
            draws = self.bases.get(self.chave) or []
            if not draws:
                messagebox.showinfo("Base vazia", "Clique em “Atualizar base de dados” primeiro.")
                return
            pesos = {k: v.get() for k, v in self.pesos_vars.items()}
            chave = self.chave
            self._ocupado(+1)
            self.status.set("Calculando...")

            def trabalho():
                try:
                    self.fila.put(("resultado", executar_geracao(chave, draws, concurso, qtd, pesos)))
                except Exception as e:
                    self.fila.put(("erro", str(e)))

            threading.Thread(target=trabalho, daemon=True).start()

        def _poll(self):
            try:
                while True:
                    msg = self.fila.get_nowait()
                    t = msg[0]
                    if t == "status":
                        self.status.set(msg[1])
                    elif t == "base":
                        _, chave, d = msg
                        self.bases[chave] = d
                        self.atualizadas.add(chave)
                        self.atualizando.discard(chave)
                        self._ocupado(-1)
                        self.status.set(f"{JOGOS[chave]['nome']}: base atualizada ({len(d)} concursos).")
                        if chave == self.chave:
                            self._set_conc_padrao()
                            self._info_base()
                    elif t == "erro_base":
                        _, chave, e = msg
                        self.atualizando.discard(chave)
                        self.atualizadas.add(chave)
                        self._ocupado(-1)
                        self.status.set(f"Falha ao atualizar: {e}")
                        if chave == self.chave and not self.bases.get(chave):
                            messagebox.showwarning("Sem dados", f"{e}\n\nVerifique a internet/firewall e tente novamente.")
                    elif t == "resultado":
                        self._ocupado(-1)
                        self.resultado = msg[1]
                        self.status.set(f"{len(msg[1]['jogos'])} jogos gerados para o concurso {msg[1]['concurso']}.")
                        self._redesenhar()
                        self.canvas.yview_moveto(0)
                    elif t == "erro":
                        self._ocupado(-1)
                        self.status.set("Erro.")
                        messagebox.showerror("Erro", msg[1])
            except queue.Empty:
                pass
            self.after(120, self._poll)

        # ---------- desenho ----------
        def _bola(self, x, y, n, fill, fg="white", r=16):
            self.canvas.create_oval(x - r, y - r, x + r, y + r, fill=fill, outline="")
            self.canvas.create_text(x, y, text=f"{n:02d}", fill=fg, font=(FONTE, 10, "bold"))

        def _redesenhar(self):
            c = self.canvas
            c.delete("all")
            W = max(c.winfo_width(), 760)
            res = self.resultado
            if not res or res["chave"] != self.chave:
                c.create_text(W // 2, 120, text="Informe o concurso e a quantidade de jogos\ne clique em GERAR JOGOS.",
                              font=(FONTE, 13), fill=CINZA, justify="center")
                self.lbl_res.configure(text="Resultado")
                c.configure(scrollregion=(0, 0, W, 300))
                return
            cfg = JOGOS[res["chave"]]
            cor, clara, escura = cfg["cor"], cfg["clara"], cfg["escura"]
            real = res["real"]
            rs = set(real) if real else set()
            m = res["meta"]
            self.lbl_res.configure(text=f"{cfg['nome']} — concurso {res['concurso']}")

            y = 12
            if real:
                c.create_rectangle(10, y, W - 24, y + 62, fill="#fff8e1", outline="#f2b705")
                c.create_text(22, y + 10, anchor="nw", fill="#7a5b00", font=(FONTE, 10, "bold"),
                              text="Concurso já sorteado — TESTE RETROATIVO (só dados anteriores a ele). Resultado real:")
                for i, n in enumerate(real):
                    self._bola(34 + i * 36, y + 46, n, "#f2b705", "#3d2e00", r=13)
                y += 74

            c.create_text(16, y, anchor="nw", text="MELHORES DEZENAS (ranking do modelo)",
                          font=(FONTE, 10, "bold"), fill=escura)
            y += 26
            x = 34
            for n, s in res["ranking"]:
                if x + 22 > W - 24:
                    x = 34
                    y += 58
                self._bola(x, y + 16, n, cor)
                c.create_text(x, y + 40, text=f"{s * 100:.0f}", font=(FONTE, 8), fill=CINZA)
                x += 44
            y += 62

            c.create_text(16, y, anchor="nw", fill=CINZA, font=(FONTE, 8), width=W - 50,
                          text=(f"Base: {m['n_hist']} concursos • mesmo final (…{m['final']}): {m['n_final']} concursos • "
                                f"soma aceita: {m['soma'][0]}–{m['soma'][1]} • ímpares: {', '.join(map(str, m['impares']))} • "
                                f"máx. sequência: {m['seq']} • repetidas do anterior: {', '.join(map(str, m['repetidas']))}"))
            y += 40
            c.create_line(16, y, W - 30, y, fill="#e5e7eb")
            y += 12
            c.create_text(16, y, anchor="nw", text="JOGOS GERADOS", font=(FONTE, 10, "bold"), fill=escura)
            y += 28

            for i, j in enumerate(res["jogos"], 1):
                if i % 2 == 0:
                    c.create_rectangle(10, y - 4, W - 24, y + 62, fill=clara, outline="")
                c.create_text(18, y + 14, anchor="w", text=f"Jogo {i:02d}", font=(FONTE, 10, "bold"), fill=escura)
                for k, n in enumerate(j["dezenas"]):
                    if n in rs:
                        self._bola(100 + k * 36, y + 14, n, "#f2b705", "#3d2e00", r=14)
                    else:
                        self._bola(100 + k * 36, y + 14, n, cor, r=14)
                info = (f"Σ {j['soma']}  •  {j['impares']} ímpares / {cfg['dezenas'] - j['impares']} pares  •  "
                        f"{j['repetidas']} repetidas do anterior  •  pontuação {j['score'] * 100:.0f}")
                if "acertos" in j:
                    info += f"  •  ACERTOS: {j['acertos']}"
                c.create_text(100, y + 46, anchor="w", text=info, font=(FONTE, 8),
                              fill="#b45309" if "acertos" in j else CINZA)
                y += 70
            c.configure(scrollregion=(0, 0, W, y + 20))

        # ---------- exportação ----------
        def _texto(self, csv=False):
            r = self.resultado
            if not r:
                return ""
            cfg = JOGOS[r["chave"]]
            sep = ";" if csv else " - "
            linhas = []
            if not csv:
                linhas.append(f"{cfg['nome']} — concurso {r['concurso']} — gerado em {r['gerado_em']:%d/%m/%Y %H:%M}")
                linhas.append("Melhores dezenas: " + ", ".join(f"{n:02d}" for n, _ in r["ranking"]))
                linhas.append("")
            else:
                linhas.append("jogo;" + ";".join(f"d{i + 1}" for i in range(cfg["dezenas"])) + ";soma;impares;pontuacao")
            for i, j in enumerate(r["jogos"], 1):
                d = sep.join(f"{n:02d}" for n in j["dezenas"])
                if csv:
                    linhas.append(f"{i};{d};{j['soma']};{j['impares']};{j['score'] * 100:.0f}")
                else:
                    extra = f"   (acertos: {j['acertos']})" if "acertos" in j else ""
                    linhas.append(f"Jogo {i:02d}: {d}{extra}")
            return "\n".join(linhas)

        def _copiar(self):
            t = self._texto()
            if t:
                self.clipboard_clear()
                self.clipboard_append(t)
                self.status.set("Jogos copiados para a área de transferência.")

        def _salvar(self):
            if not self.resultado:
                return
            r = self.resultado
            nome = f"{r['chave']}_{r['concurso']}"
            p = filedialog.asksaveasfilename(defaultextension=".txt", initialfile=nome,
                                             filetypes=[("Texto", "*.txt"), ("CSV (Excel)", "*.csv")])
            if p:
                with open(p, "w", encoding="utf-8-sig") as f:
                    f.write(self._texto(csv=p.lower().endswith(".csv")))
                self.status.set(f"Salvo em {p}")

    App().mainloop()


if __name__ == "__main__":
    rodar_gui()
