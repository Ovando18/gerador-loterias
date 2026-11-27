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
import re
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
# CONFERÊNCIA DE JOGOS
# ----------------------------------------------------------------------------
MEUS_JOGOS_DIR = os.path.join(CACHE_DIR, "meus_jogos")

# Nome da faixa de premiação por número de acertos (só as que premiam)
FAIXAS = {
    "megasena": {4: "Quadra", 5: "Quina", 6: "Sena"},
    "lotofacil": {11: "11 pontos", 12: "12 pontos", 13: "13 pontos", 14: "14 pontos", 15: "15 pontos"},
    "quina": {2: "Duque", 3: "Terno", 4: "Quadra", 5: "Quina"},
}

_SO_NUMEROS = re.compile(r"^[\d\s,;.\-–—|/]*$")
_ROTULO = re.compile(r"^\s*jogo\s*\d+\s*[:.\-–)]?", re.IGNORECASE)


def _validar_dezenas(nums, chave):
    """Retorna texto do problema ou None se o jogo é válido."""
    cfg = JOGOS[chave]
    if len(nums) != cfg["dezenas"]:
        return f"tem {len(nums)} dezenas (esperado {cfg['dezenas']})"
    if len(set(nums)) != len(nums):
        return "tem dezenas repetidas"
    fora = [n for n in nums if not 1 <= n <= cfg["universo"]]
    if fora:
        return f"tem dezena fora de 1–{cfg['universo']}: {', '.join(f'{n:02d}' for n in fora)}"
    return None


def parse_jogos(texto, chave):
    """Lê um jogo por linha. Aceita separadores variados e rótulos como 'Jogo 01:'.
    Retorna (lista_de_jogos, avisos). Linhas com letras (títulos) são ignoradas."""
    jogos, avisos = [], []
    for i, linha in enumerate(texto.splitlines(), 1):
        t = re.sub(r"\(.*?\)", " ", linha)      # remove "(acertos: 8)" etc.
        t = _ROTULO.sub(" ", t)
        if not t.strip() or not _SO_NUMEROS.match(t):
            continue
        nums = [int(x) for x in re.findall(r"\d+", t)]
        if not nums:
            continue
        erro = _validar_dezenas(nums, chave)
        if erro:
            avisos.append(f"Linha {i}: {erro} — ignorada.")
            continue
        jogos.append(sorted(nums))
    vistos, rep = set(), 0
    for j in jogos:
        rep += tuple(j) in vistos
        vistos.add(tuple(j))
    if rep:
        avisos.append(f"Atenção: {rep} jogo(s) repetido(s) na lista.")
    return jogos, avisos


def parse_dezenas_sorteadas(texto, chave):
    """Lê as dezenas sorteadas digitadas. Retorna (lista, erro)."""
    nums = [int(x) for x in re.findall(r"\d+", texto or "")]
    if not nums:
        return None, None
    erro = _validar_dezenas(nums, chave)
    if erro:
        return None, f"Resultado informado {erro}."
    return sorted(nums), None


def ler_jogos_arquivo(caminho, chave):
    """Importa .json (formato do app), .csv (colunas d1..dN) ou .txt/qualquer texto.
    Retorna (jogos, avisos, meta) — meta pode trazer 'jogo' e 'concurso'."""
    ext = os.path.splitext(caminho)[1].lower()
    with open(caminho, "r", encoding="utf-8-sig") as f:
        bruto = f.read()
    meta = {}
    if ext == ".json":
        d = json.loads(bruto)
        lista = d.get("jogos", []) if isinstance(d, dict) else d
        if isinstance(d, dict):
            meta = {k: d[k] for k in ("jogo", "concurso") if k in d}
        alvo = meta.get("jogo", chave)
        linhas = []
        for it in lista:
            dz = it.get("dezenas", []) if isinstance(it, dict) else it
            linhas.append(" ".join(str(int(x)) for x in dz))
        jogos, avisos = parse_jogos("\n".join(linhas), alvo if alvo in JOGOS else chave)
        return jogos, avisos, meta
    if ext == ".csv":
        linhas = [l for l in bruto.splitlines() if l.strip()]
        sep = ";" if linhas and linhas[0].count(";") >= linhas[0].count(",") else ","
        cab = [c.strip().lower() for c in linhas[0].split(sep)] if linhas else []
        idx = [i for i, c in enumerate(cab) if re.fullmatch(r"d\d+", c)]
        corpo = linhas[1:] if cab and not cab[0].isdigit() else linhas
        saida = []
        for l in corpo:
            campos = l.split(sep)
            if idx:
                campos = [campos[i] for i in idx if i < len(campos)]
            elif cab and not cab[0].isdigit():
                campos = campos[1:]
            saida.append(" ".join(campos))
        jogos, avisos = parse_jogos("\n".join(saida), chave)
        return jogos, avisos, meta
    jogos, avisos = parse_jogos(bruto, chave)
    return jogos, avisos, meta


def salvar_jogos_arquivo(caminho, chave, concurso, jogos):
    ext = os.path.splitext(caminho)[1].lower()
    K = JOGOS[chave]["dezenas"]
    if ext == ".json":
        with open(caminho, "w", encoding="utf-8") as f:
            json.dump({"jogo": chave, "concurso": concurso,
                       "jogos": [{"numero": i, "dezenas": j} for i, j in enumerate(jogos, 1)]},
                      f, ensure_ascii=False, indent=1)
    elif ext == ".csv":
        with open(caminho, "w", encoding="utf-8-sig", newline="") as f:
            f.write("jogo;" + ";".join(f"d{i}" for i in range(1, K + 1)) + "\n")
            for i, j in enumerate(jogos, 1):
                f.write(f"{i};" + ";".join(f"{n:02d}" for n in j) + "\n")
    else:
        with open(caminho, "w", encoding="utf-8-sig") as f:
            f.write("\n".join(f"Jogo {i:03d}: " + " ".join(f"{n:02d}" for n in j)
                              for i, j in enumerate(jogos, 1)) + "\n")


def conferir_jogos(jogos, sorteadas, chave):
    """Compara cada jogo com as dezenas sorteadas. Resultado ordenado por acertos (desc)."""
    rs = set(sorteadas)
    faixas = FAIXAS[chave]
    itens = []
    for i, d in enumerate(jogos, 1):
        ac = sorted(rs & set(d))
        itens.append({"numero": i, "dezenas": d, "acertos": len(ac), "acertadas": ac,
                      "faixa": faixas.get(len(ac))})
    itens.sort(key=lambda x: (-x["acertos"], x["numero"]))
    dist = Counter(x["acertos"] for x in itens)
    premiados = sum(1 for x in itens if x["faixa"])
    return {
        "chave": chave, "sorteadas": sorted(rs), "itens": itens, "distribuicao": dict(dist),
        "total": len(itens), "premiados": premiados,
        "melhor": itens[0]["acertos"] if itens else 0,
        "por_faixa": {n: dist.get(a, 0) for a, n in faixas.items()},
    }


def buscar_resultado(chave, concurso, draws=None):
    """Resultado oficial de um concurso: base local primeiro, depois a API.
    Retorna (sorteio|None, mensagem_de_erro|None)."""
    for d in (draws or []):
        if d["concurso"] == concurso:
            return d, None
    p, erro = _buscar(JOGOS[chave]["api"], f"/{concurso}")
    if p and p["concurso"] == concurso:
        return p, None
    if erro is None or p:
        return None, f"Concurso {concurso} não encontrado (talvez ainda não tenha sido sorteado)."
    return None, (f"Concurso {concurso} indisponível ({type(erro).__name__}). "
                  f"Se ainda não foi sorteado, tente após o sorteio; senão digite as dezenas manualmente.")


def texto_geracao(r, csv=False):
    """Texto (ou CSV) dos jogos gerados — usado pelo app desktop e pelo web."""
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


# ----------------------------------------------------------------------------
# HISTÓRICO IMPORTADO (plano B quando a internet/API da Caixa não está disponível)
# ----------------------------------------------------------------------------
def _linhas_para_sorteios(linhas, chave):
    """linhas: lista de listas de células. Procura o cabeçalho com 'Concurso' e colunas 'Bola N'
    (formato da planilha de resultados da Caixa)."""
    cfg = JOGOS[chave]
    cab, ini = None, 0
    for i, l in enumerate(linhas):
        cel = [str(c).strip().lower() if c is not None else "" for c in l]
        if "concurso" in cel and any(re.fullmatch(r"bola\s*\d+", c) for c in cel):
            cab, ini = cel, i + 1
            break
    if cab is None:
        raise ValueError("Não encontrei as colunas 'Concurso' e 'Bola1…BolaN' no arquivo.")
    ic = cab.index("concurso")
    ib = [k for k, c in enumerate(cab) if re.fullmatch(r"bola\s*\d+", c)]
    idt = next((k for k, c in enumerate(cab) if c.startswith("data")), None)
    saida = []
    for l in linhas[ini:]:
        try:
            num = int(float(str(l[ic]).strip()))
            dez = sorted(int(float(str(l[k]).strip())) for k in ib if k < len(l) and str(l[k]).strip() not in ("", "None"))
        except (ValueError, TypeError, IndexError):
            continue
        if len(dez) != cfg["dezenas"] or len(set(dez)) != len(dez) or not all(1 <= x <= cfg["universo"] for x in dez):
            continue
        data = str(l[idt]).split(" ")[0] if idt is not None and idt < len(l) and l[idt] is not None else ""
        saida.append({"concurso": num, "data": data, "dezenas": dez})
    return saida


def ler_historico_arquivo(caminho, chave):
    """Importa histórico de resultados: .xlsx/.csv (planilha da Caixa) ou .json (lista de concursos)."""
    ext = os.path.splitext(caminho)[1].lower()
    cfg = JOGOS[chave]
    if ext == ".json":
        with open(caminho, "r", encoding="utf-8-sig") as f:
            d = json.load(f)
        lista = d if isinstance(d, list) else d.get("concursos", d.get("resultados", []))
        out = []
        for item in lista:
            p = parse_sorteio(item)
            if p and len(p["dezenas"]) == cfg["dezenas"] and all(1 <= x <= cfg["universo"] for x in p["dezenas"]):
                out.append(p)
    elif ext in (".xlsx", ".xlsm"):
        try:
            import openpyxl
        except ImportError:
            raise RuntimeError("Para ler .xlsx instale o pacote openpyxl (pip install openpyxl).")
        wb = openpyxl.load_workbook(caminho, read_only=True, data_only=True)
        out = []
        for ws in wb.worksheets:
            try:
                out = _linhas_para_sorteios([list(r) for r in ws.iter_rows(values_only=True)], chave)
                if out:
                    break
            except ValueError:
                continue
        wb.close()
    elif ext == ".csv":
        with open(caminho, "r", encoding="utf-8-sig", errors="replace") as f:
            bruto = f.read()
        sep = ";" if bruto.count(";") >= bruto.count(",") else ","
        out = _linhas_para_sorteios([l.split(sep) for l in bruto.splitlines()], chave)
    else:
        raise ValueError("Formato não suportado. Use .xlsx, .csv ou .json.")
    if not out:
        raise ValueError(f"Nenhum concurso válido de {cfg['nome']} encontrado no arquivo "
                         f"(esperado {cfg['dezenas']} dezenas entre 1 e {cfg['universo']}).")
    return sorted({d["concurso"]: d for d in out}.values(), key=lambda d: d["concurso"])


def mesclar_historico(chave, novos):
    """Junta concursos importados ao cache local (os importados prevalecem) e salva."""
    base = {d["concurso"]: d for d in carregar_cache(chave)}
    base.update({d["concurso"]: d for d in novos})
    lista = sorted(base.values(), key=lambda d: d["concurso"])
    salvar_cache(chave, lista)
    return lista


def texto_conferencia(conf, concurso, so_premiados=False, csv=False):
    cfg = JOGOS[conf["chave"]]
    itens = [x for x in conf["itens"] if x["faixa"]] if so_premiados else conf["itens"]
    if csv:
        L = ["jogo;" + ";".join(f"d{i}" for i in range(1, cfg["dezenas"] + 1)) + ";acertos;faixa;dezenas_acertadas"]
        for x in itens:
            L.append(f"{x['numero']};" + ";".join(f"{n:02d}" for n in x["dezenas"]) +
                     f";{x['acertos']};{x['faixa'] or ''};" + " ".join(f"{n:02d}" for n in x["acertadas"]))
        return "\n".join(L)
    L = [f"{cfg['nome']} — conferência do concurso {concurso}",
         "Dezenas sorteadas: " + " ".join(f"{n:02d}" for n in conf["sorteadas"]),
         f"Jogos conferidos: {conf['total']}  |  premiados: {conf['premiados']}  |  melhor: {conf['melhor']} acertos"]
    for nome, q in conf["por_faixa"].items():
        L.append(f"  {nome}: {q}")
    L.append("")
    for x in itens:
        faixa = f"  [{x['faixa']}]" if x["faixa"] else ""
        L.append(f"Jogo {x['numero']:03d}: " + " ".join(f"{n:02d}" for n in x["dezenas"]) +
                 f"  → {x['acertos']} acertos{faixa}")
    return "\n".join(L)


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
            self.conf = None              # última conferência exibida
            self.conf_concurso = None
            self.modo = "gerar"
            self._conferir_apos_buscar = False
            self._scroll_alvo = None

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

            # alternância de modo (Gerar / Conferir)
            self.btns_modo = {}
            for k, txt in (("conferir", "✔  CONFERIR"), ("gerar", "★  GERAR")):
                b = tk.Button(self.header, text=txt, font=(FONTE, 10, "bold"), bd=0, cursor="hand2",
                              padx=16, pady=8, command=lambda kk=k: self._modo(kk))
                b.pack(side="right", padx=(0, 10), pady=20)
                self.btns_modo[k] = b

            self.corpo_gerar = corpo = tk.Frame(self, bg=BG)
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
            self.canvas.bind("<Enter>", lambda e: self._bind_scroll(True, self.canvas))
            self.canvas.bind("<Leave>", lambda e: self._bind_scroll(False, self.canvas))
            self.canvas.bind("<Configure>", lambda e: self._redesenhar())

            self._montar_conferir()

            self.rodape = rodape = tk.Frame(self, bg=BG)
            rodape.pack(fill="x", padx=14, pady=(0, 8))
            self.status = tk.StringVar(value="Pronto.")
            tk.Label(rodape, textvariable=self.status, font=(FONTE, 9), fg=CINZA, bg=BG).pack(side="left")
            self.prog = ttk.Progressbar(rodape, mode="indeterminate", length=160)
            tk.Label(rodape, text="Ferramenta estatística: os sorteios são aleatórios. Jogue com responsabilidade.",
                     font=(FONTE, 8), fg=CINZA, bg=BG).pack(side="right")

        # ---------- scroll ----------
        def _bind_scroll(self, on, canvas=None):
            if on:
                self._scroll_alvo = canvas or self.canvas
                self.bind_all("<MouseWheel>", self._wheel)
                self.bind_all("<Button-4>", lambda e: self._scroll_alvo.yview_scroll(-2, "units"))
                self.bind_all("<Button-5>", lambda e: self._scroll_alvo.yview_scroll(2, "units"))
            else:
                self.unbind_all("<MouseWheel>")
                self.unbind_all("<Button-4>")
                self.unbind_all("<Button-5>")

        def _wheel(self, e):
            (self._scroll_alvo or self.canvas).yview_scroll(int(-e.delta / 120) * 2, "units")

        # ---------- alternância de modo ----------
        def _modo(self, m):
            self.modo = m
            if m == "gerar":
                self.corpo_conf.pack_forget()
                self.corpo_gerar.pack(fill="both", expand=True, padx=14, pady=12, before=self.rodape)
            else:
                self.corpo_gerar.pack_forget()
                self.corpo_conf.pack(fill="both", expand=True, padx=14, pady=12, before=self.rodape)
            self._estilo_modo()
            self._redesenhar_conf()

        def _estilo_modo(self):
            cfg = self._cfg()
            for k, b in self.btns_modo.items():
                if k == self.modo:
                    b.configure(bg="white", fg=cfg["escura"], activebackground="white", activeforeground=cfg["escura"])
                else:
                    b.configure(bg=cfg["escura"], fg="white", activebackground=cfg["escura"], activeforeground="white")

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
            self._estilo_conferir()
            self.conf = None
            self._set_conc_conf_padrao()
            self._redesenhar_conf()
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
                            if not self.ent_conc2.get().strip():
                                self._set_conc_conf_padrao()
                    elif t == "resultado_oficial":
                        _, chave, concurso, sorteio, erro = msg
                        self._ocupado(-1)
                        if chave != self.chave or self._conc_conf() != concurso:
                            continue  # usuário já mudou de jogo/concurso; descarta
                        if sorteio:
                            self.ent_res.delete(0, "end")
                            self.ent_res.insert(0, " ".join(f"{n:02d}" for n in sorteio["dezenas"]))
                            self._res_auto_texto = self.ent_res.get().strip()
                            self.status.set(f"Resultado oficial do concurso {concurso} carregado ({sorteio['data']}).")
                            if self._conferir_apos_buscar:
                                self._conferir_apos_buscar = False
                                self._conferir()
                        else:
                            self._conferir_apos_buscar = False
                            self.status.set(erro or "Resultado indisponível.")
                            messagebox.showinfo(
                                "Resultado indisponível",
                                f"{erro}\n\nVocê também pode digitar as dezenas sorteadas no campo “Resultado sorteado”.")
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
        def _bola(self, x, y, n, fill, fg="white", r=16, canvas=None, outline=""):
            cv = canvas or self.canvas
            cv.create_oval(x - r, y - r, x + r, y + r, fill=fill, outline=outline)
            cv.create_text(x, y, text=f"{n:02d}", fill=fg, font=(FONTE, 10 if r > 13 else 9, "bold"))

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

        # ---------- modo CONFERIR ----------
        def _montar_conferir(self):
            self.corpo_conf = tk.Frame(self, bg=BG)
            esq = tk.Frame(self.corpo_conf, bg=CARD, width=340)
            esq.pack(side="left", fill="y", padx=(0, 12))
            esq.pack_propagate(False)
            pad = {"padx": 16}

            def rotulo(t, top=8):
                tk.Label(esq, text=t, font=(FONTE, 9, "bold"), fg=CINZA, bg=CARD).pack(anchor="w", pady=(top, 3), **pad)

            def botao(pai, txt, cmd, **kw):
                return tk.Button(pai, text=txt, font=(FONTE, 9), bd=0, cursor="hand2", pady=5, command=cmd, **kw)

            rotulo("JOGO")
            self.btns_jogo_conf = {}
            linha = tk.Frame(esq, bg=CARD)
            linha.pack(fill="x", **pad)
            for k, cfg in JOGOS.items():
                b = tk.Button(linha, text=cfg["nome"], font=(FONTE, 10, "bold"), bd=0, cursor="hand2",
                              padx=6, pady=8, command=lambda kk=k: self._trocar_jogo(kk))
                b.pack(side="left", expand=True, fill="x", padx=2)
                self.btns_jogo_conf[k] = b

            rotulo("NÚMERO DO CONCURSO")
            self.var_conc2 = tk.StringVar()
            self.ent_conc2 = tk.Entry(esq, textvariable=self.var_conc2, font=(FONTE, 15, "bold"),
                                      relief="solid", bd=1, justify="center")
            self.ent_conc2.pack(fill="x", ipady=4, **pad)

            rotulo("RESULTADO SORTEADO")
            self.ent_res = tk.Entry(esq, font=(FONTE, 10), relief="solid", bd=1)
            self.ent_res.pack(fill="x", ipady=5, **pad)
            tk.Label(esq, text="Em branco: o app busca o resultado oficial. Ou digite as dezenas.",
                     font=(FONTE, 8), fg=CINZA, bg=CARD, wraplength=300, justify="left").pack(anchor="w", pady=(2, 4), **pad)
            self.btn_buscar = botao(esq, "Buscar resultado oficial", self._buscar_oficial)
            self.btn_buscar.pack(fill="x", **pad)
            self._res_auto_texto = None
            self.var_conc2.trace_add("write", self._conc2_mudou)

            rotulo("MEUS JOGOS  (um por linha)", top=10)
            quadro = tk.Frame(esq, bg=CARD)
            quadro.pack(fill="x", **pad)
            self.txt_jogos = tk.Text(quadro, height=9, width=10, font=("Consolas", 9), relief="solid", bd=1,
                                     wrap="none", undo=True)
            sb = ttk.Scrollbar(quadro, orient="vertical", command=self.txt_jogos.yview)
            self.txt_jogos.configure(yscrollcommand=sb.set)
            sb.pack(side="right", fill="y")
            self.txt_jogos.pack(side="left", fill="x", expand=True)

            l1 = tk.Frame(esq, bg=CARD)
            l1.pack(fill="x", pady=(5, 0), **pad)
            self.btn_import = botao(l1, "Importar…", self._importar)
            self.btn_import.pack(side="left", expand=True, fill="x", padx=(0, 3))
            self.btn_usar = botao(l1, "Usar jogos gerados", self._usar_gerados)
            self.btn_usar.pack(side="left", expand=True, fill="x", padx=(3, 0))
            l2 = tk.Frame(esq, bg=CARD)
            l2.pack(fill="x", pady=(4, 0), **pad)
            self.btn_salvar_j = botao(l2, "Salvar jogos…", self._salvar_jogos)
            self.btn_salvar_j.pack(side="left", expand=True, fill="x", padx=(0, 3))
            self.btn_limpar = botao(l2, "Limpar", self._limpar_jogos)
            self.btn_limpar.pack(side="left", expand=True, fill="x", padx=(3, 0))
            self.lbl_njogos = tk.Label(esq, text="Cole aqui ou use Importar (json, csv, txt).", font=(FONTE, 8),
                                       fg=CINZA, bg=CARD, wraplength=300, justify="left")
            self.lbl_njogos.pack(anchor="w", pady=(5, 0), **pad)

            self.btn_conferir = tk.Button(esq, text="CONFERIR JOGOS", font=(FONTE, 13, "bold"), bd=0, fg="white",
                                          cursor="hand2", pady=9, command=self._conferir)
            self.btn_conferir.pack(fill="x", pady=(10, 6), **pad)

            # painel direito
            dir_ = tk.Frame(self.corpo_conf, bg=CARD)
            dir_.pack(side="left", fill="both", expand=True)
            barra = tk.Frame(dir_, bg=CARD)
            barra.pack(fill="x", padx=14, pady=(10, 0))
            self.lbl_res2 = tk.Label(barra, text="Conferência", font=(FONTE, 12, "bold"), fg=TXT, bg=CARD)
            self.lbl_res2.pack(side="left")
            self.btn_export2 = tk.Button(barra, text="Exportar…", font=(FONTE, 9), bd=0, cursor="hand2",
                                         command=self._exportar_conf, padx=10, pady=4)
            self.btn_export2.pack(side="right")
            self.btn_copiar2 = tk.Button(barra, text="Copiar", font=(FONTE, 9), bd=0, cursor="hand2",
                                         command=self._copiar_conf, padx=10, pady=4)
            self.btn_copiar2.pack(side="right", padx=6)
            self.var_so_premiados = tk.BooleanVar(value=False)
            self.chk_premiados = tk.Checkbutton(barra, text="Só premiados", variable=self.var_so_premiados,
                                                font=(FONTE, 9), bg=CARD, activebackground=CARD, bd=0,
                                                command=self._redesenhar_conf)
            self.chk_premiados.pack(side="right", padx=10)

            quadro2 = tk.Frame(dir_, bg=CARD)
            quadro2.pack(fill="both", expand=True, padx=6, pady=6)
            self.canvas2 = tk.Canvas(quadro2, bg=CARD, highlightthickness=0)
            sb2 = ttk.Scrollbar(quadro2, orient="vertical", command=self.canvas2.yview)
            self.canvas2.configure(yscrollcommand=sb2.set)
            sb2.pack(side="right", fill="y")
            self.canvas2.pack(side="left", fill="both", expand=True)
            self.canvas2.bind("<Enter>", lambda e: self._bind_scroll(True, self.canvas2))
            self.canvas2.bind("<Leave>", lambda e: self._bind_scroll(False, self.canvas2))
            self.canvas2.bind("<Configure>", lambda e: self._redesenhar_conf())

        def _estilo_conferir(self):
            cfg = self._cfg()
            for k, b in self.btns_jogo_conf.items():
                c = JOGOS[k]
                if k == self.chave:
                    b.configure(bg=c["cor"], fg="white", activebackground=c["escura"], activeforeground="white")
                else:
                    b.configure(bg=c["clara"], fg=c["cor"], activebackground=c["clara"], activeforeground=c["escura"])
            self.btn_conferir.configure(bg=cfg["cor"], activebackground=cfg["escura"], activeforeground="white")
            for b in (self.btn_buscar, self.btn_import, self.btn_usar, self.btn_salvar_j, self.btn_limpar,
                      self.btn_export2, self.btn_copiar2):
                b.configure(bg=cfg["clara"], fg=cfg["escura"], activebackground=cfg["clara"])
            self._estilo_modo()

        def _conc_conf(self):
            try:
                n = int(self.var_conc2.get().strip())
                return n if n >= 1 else None
            except ValueError:
                return None

        def _set_conc_conf_padrao(self):
            u = self._ultimo()
            self.var_conc2.set(str(u["concurso"]) if u else "")

        def _conc2_mudou(self, *_):
            # se o resultado veio da busca oficial e o concurso mudou, ele deixa de valer
            if self._res_auto_texto is not None and self.ent_res.get().strip() == self._res_auto_texto:
                self.ent_res.delete(0, "end")
            self._res_auto_texto = None

        def _preencher_jogos(self, jogos):
            self.txt_jogos.delete("1.0", "end")
            self.txt_jogos.insert("1.0", "\n".join(" ".join(f"{n:02d}" for n in j) for j in jogos))

        def _buscar_oficial(self, conferir=False):
            conc = self._conc_conf()
            if conc is None:
                messagebox.showwarning("Concurso", "Informe o número do concurso.")
                return
            self._conferir_apos_buscar = conferir
            chave, draws = self.chave, self.bases.get(self.chave) or []
            self._ocupado(+1)
            self.status.set(f"Buscando o resultado do concurso {conc}...")

            def trabalho():
                try:
                    s, e = buscar_resultado(chave, conc, draws)
                except Exception as ex:
                    s, e = None, str(ex)
                self.fila.put(("resultado_oficial", chave, conc, s, e))

            threading.Thread(target=trabalho, daemon=True).start()

        def _importar(self):
            ini = MEUS_JOGOS_DIR if os.path.isdir(MEUS_JOGOS_DIR) else os.path.expanduser("~")
            p = filedialog.askopenfilename(title="Importar jogos", initialdir=ini,
                                           filetypes=[("Jogos (json, csv, txt)", "*.json *.csv *.txt"), ("Todos", "*.*")])
            if p:
                self.importar_arquivo(p)

        def importar_arquivo(self, p):
            try:
                jogos, avisos, meta = ler_jogos_arquivo(p, self.chave)
                if not jogos:  # talvez o arquivo seja de outro jogo: tenta detectar
                    for k in JOGOS:
                        if k != self.chave:
                            j2, a2, m2 = ler_jogos_arquivo(p, k)
                            if j2:
                                jogos, avisos, meta = j2, a2, dict(m2, jogo=k)
                                break
            except Exception as e:
                messagebox.showerror("Erro ao importar", f"Não consegui ler o arquivo:\n{e}")
                return
            if not jogos:
                messagebox.showwarning("Importar", "Nenhum jogo válido encontrado no arquivo.\n\n" + "\n".join(avisos[:6]))
                return
            if meta.get("jogo") in JOGOS and meta["jogo"] != self.chave:
                self._trocar_jogo(meta["jogo"])
            if meta.get("concurso"):
                self.var_conc2.set(str(meta["concurso"]))
            self._preencher_jogos(jogos)
            self._info_jogos(len(jogos), avisos)
            self.status.set(f"{len(jogos)} jogos importados de {os.path.basename(p)}.")

        def _info_jogos(self, n, avisos):
            t = f"{n} jogo(s) válido(s)"
            if avisos:
                t += f" • {len(avisos)} aviso(s): " + " ".join(avisos[:2])
            self.lbl_njogos.configure(text=t)

        def _usar_gerados(self):
            r = self.resultado
            if not r or r["chave"] != self.chave or not r["jogos"]:
                messagebox.showinfo("Jogos gerados", "Ainda não há jogos gerados para este jogo. Use o modo GERAR primeiro.")
                return
            self.var_conc2.set(str(r["concurso"]))
            self._preencher_jogos([j["dezenas"] for j in r["jogos"]])
            self._info_jogos(len(r["jogos"]), [])

        def _salvar_jogos(self):
            jogos, _ = parse_jogos(self.txt_jogos.get("1.0", "end"), self.chave)
            if not jogos:
                messagebox.showinfo("Salvar", "Não há jogos válidos para salvar.")
                return
            os.makedirs(MEUS_JOGOS_DIR, exist_ok=True)
            conc = self._conc_conf() or 0
            p = filedialog.asksaveasfilename(
                initialdir=MEUS_JOGOS_DIR, initialfile=f"{self.chave}_{conc}", defaultextension=".json",
                filetypes=[("JSON", "*.json"), ("CSV (Excel)", "*.csv"), ("Texto", "*.txt")])
            if p:
                salvar_jogos_arquivo(p, self.chave, conc, jogos)
                self.status.set(f"{len(jogos)} jogos salvos em {p}")

        def _limpar_jogos(self):
            self.txt_jogos.delete("1.0", "end")
            self.lbl_njogos.configure(text="Cole aqui ou use Importar (json, csv, txt).")
            self.conf = None
            self._redesenhar_conf()

        def _conferir(self):
            conc = self._conc_conf()
            if conc is None:
                messagebox.showwarning("Concurso", "Informe o número do concurso.")
                return
            jogos, avisos = parse_jogos(self.txt_jogos.get("1.0", "end"), self.chave)
            self._info_jogos(len(jogos), avisos)
            if not jogos:
                messagebox.showwarning(
                    "Meus jogos",
                    f"Nenhum jogo válido para {self._cfg()['nome']} ({self._cfg()['dezenas']} dezenas por jogo).\n\n"
                    + "\n".join(avisos[:6]))
                return
            sorteadas, erro = parse_dezenas_sorteadas(self.ent_res.get(), self.chave)
            if erro:
                messagebox.showwarning("Resultado sorteado", erro)
                return
            if sorteadas is None:               # campo vazio: busca o oficial e confere em seguida
                self._buscar_oficial(conferir=True)
                return
            conf = conferir_jogos(jogos, sorteadas, self.chave)
            oficial = self._res_auto_texto is not None and self.ent_res.get().strip() == self._res_auto_texto
            conf["origem"] = "resultado oficial" if oficial else "dezenas informadas por você"
            conf["avisos"] = avisos
            self.conf, self.conf_concurso = conf, conc
            self.status.set(f"{conf['total']} jogos conferidos: {conf['premiados']} premiado(s), melhor com {conf['melhor']} acertos.")
            self._redesenhar_conf()
            self.canvas2.yview_moveto(0)

        def _redesenhar_conf(self):
            c = self.canvas2
            c.delete("all")
            W = max(c.winfo_width(), 760)
            conf = self.conf
            if not conf or conf["chave"] != self.chave:
                c.create_text(W // 2, 120, font=(FONTE, 13), fill=CINZA, justify="center",
                              text="Cole seus jogos, informe o concurso\ne clique em CONFERIR JOGOS.")
                self.lbl_res2.configure(text="Conferência")
                c.configure(scrollregion=(0, 0, W, 300))
                return
            cfg = JOGOS[conf["chave"]]
            cor, clara, escura = cfg["cor"], cfg["clara"], cfg["escura"]
            OURO, OURO_TXT = "#f2b705", "#3d2e00"
            rs = set(conf["sorteadas"])
            self.lbl_res2.configure(text=f"{cfg['nome']} — conferência do concurso {self.conf_concurso}")

            y = 12
            c.create_text(16, y, anchor="nw", font=(FONTE, 10, "bold"), fill=escura,
                          text=f"DEZENAS SORTEADAS  ({conf['origem']})")
            y += 26
            for i, n in enumerate(conf["sorteadas"]):
                self._bola(34 + i * 36, y + 14, n, OURO, OURO_TXT, r=14, canvas=c)
            y += 42

            c.create_text(16, y, anchor="nw", font=(FONTE, 11, "bold"), fill=TXT,
                          text=(f"{conf['total']} jogos conferidos   •   {conf['premiados']} premiado(s)   •   "
                                f"melhor resultado: {conf['melhor']} acertos"))
            y += 30
            x = 16
            for nome, q in conf["por_faixa"].items():
                ativo = q > 0
                c.create_rectangle(x, y, x + 118, y + 50, fill=cor if ativo else "#f3f4f6", outline="")
                c.create_text(x + 59, y + 18, text=str(q), font=(FONTE, 16, "bold"), fill="white" if ativo else "#9ca3af")
                c.create_text(x + 59, y + 39, text=nome, font=(FONTE, 8), fill="white" if ativo else "#9ca3af")
                x += 126
                if x + 118 > W - 24:
                    x = 16
                    y += 58
            y += 62
            dist = ", ".join(f"{a} acertos: {q}" for a, q in sorted(conf["distribuicao"].items(), reverse=True))
            c.create_text(16, y, anchor="nw", font=(FONTE, 8), fill=CINZA, width=W - 50, text="Distribuição — " + dist)
            y += 34
            for av in conf.get("avisos", [])[:6]:
                c.create_text(16, y, anchor="nw", font=(FONTE, 8), fill="#b45309", width=W - 50, text=av)
                y += 16
            c.create_line(16, y + 4, W - 30, y + 4, fill="#e5e7eb")
            y += 14

            itens = [x for x in conf["itens"] if x["faixa"]] if self.var_so_premiados.get() else conf["itens"]
            c.create_text(16, y, anchor="nw", font=(FONTE, 10, "bold"), fill=escura,
                          text="JOGOS (do maior para o menor número de acertos)")
            y += 28
            if not itens:
                c.create_text(16, y, anchor="nw", font=(FONTE, 11), fill=CINZA, text="Nenhum jogo premiado neste concurso.")
                y += 30
            K = cfg["dezenas"]
            for it in itens:
                premiado = bool(it["faixa"])
                if premiado:
                    c.create_rectangle(10, y - 4, W - 24, y + 34, fill="#fff8e1", outline="")
                    c.create_rectangle(10, y - 4, 14, y + 34, fill=cor, outline="")
                elif it["numero"] % 2 == 0:
                    c.create_rectangle(10, y - 4, W - 24, y + 34, fill="#f9fafb", outline="")
                c.create_text(22, y + 15, anchor="w", text=f"Jogo {it['numero']:03d}", font=(FONTE, 10, "bold"), fill=escura)
                c.create_rectangle(96, y + 3, 148, y + 27, fill=cor if premiado else "#e5e7eb", outline="")
                c.create_text(122, y + 15, text=f"{it['acertos']} ac.", font=(FONTE, 9, "bold"),
                              fill="white" if premiado else "#4b5563")
                for k, n in enumerate(it["dezenas"]):
                    if n in rs:
                        self._bola(172 + k * 30, y + 15, n, OURO, OURO_TXT, r=12, canvas=c)
                    else:
                        self._bola(172 + k * 30, y + 15, n, "white", "#9ca3af", r=12, canvas=c, outline="#d1d5db")
                if premiado:
                    c.create_text(172 + K * 30 + 8, y + 15, anchor="w", text=it["faixa"],
                                  font=(FONTE, 10, "bold"), fill=escura)
                y += 42
            c.configure(scrollregion=(0, 0, W, y + 20))

        def _texto_conf(self, csv=False):
            if not self.conf:
                return ""
            return texto_conferencia(self.conf, self.conf_concurso, self.var_so_premiados.get(), csv)

        def _copiar_conf(self):
            t = self._texto_conf()
            if t:
                self.clipboard_clear()
                self.clipboard_append(t)
                self.status.set("Conferência copiada para a área de transferência.")

        def _exportar_conf(self):
            if not self.conf:
                return
            p = filedialog.asksaveasfilename(defaultextension=".txt",
                                             initialfile=f"conferencia_{self.chave}_{self.conf_concurso}",
                                             filetypes=[("Texto", "*.txt"), ("CSV (Excel)", "*.csv")])
            if p:
                with open(p, "w", encoding="utf-8-sig") as f:
                    f.write(self._texto_conf(csv=p.lower().endswith(".csv")))
                self.status.set(f"Conferência salva em {p}")

        # ---------- exportação ----------
        def _texto(self, csv=False):
            return texto_geracao(self.resultado, csv)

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
