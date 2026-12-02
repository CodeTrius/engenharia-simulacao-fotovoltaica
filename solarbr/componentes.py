"""
Módulos e inversores.

Três origens, um formato interno:

  PAN  -> parâmetros PVsyst medidos      -> modelo PVsyst   (melhor)
  OND  -> curva de eficiência em 3 tensões
  datasheet / INMETRO -> ajuste De Soto  -> modelo De Soto  (aceitável)

O campo `origem` acompanha o componente até o relatório. Você precisa saber
se aquele número veio de laboratório ou de ajuste, porque a incerteza muda.
"""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass, asdict, field
from pathlib import Path

import numpy as np


# ================================================================= Módulo

@dataclass
class Modulo:
    nome: str
    fabricante: str = ""
    modelo_dc: str = "desoto"          # 'desoto' | 'pvsyst'
    origem: str = "datasheet"          # 'PAN' | 'datasheet' | 'inmetro'

    # placa (STC)
    p_nom: float = 0.0                 # W
    v_mp: float = 0.0
    i_mp: float = 0.0
    v_oc: float = 0.0
    i_sc: float = 0.0
    alpha_sc: float = 0.0              # A/°C  (absoluto)
    beta_voc: float = 0.0              # V/°C  (absoluto, negativo)
    gamma_pmp: float = -0.0035         # 1/°C  (relativo)
    celulas_serie: int = 0
    area: float = 0.0                  # m2

    # parâmetros do modelo (preenchidos por ajuste ou pelo PAN)
    params: dict = field(default_factory=dict)

    # térmico (Faiman)
    u0: float = 25.0
    u1: float = 6.84

    # IAM
    iam_b0: float = 0.05


def _fisicamente_valido(p: dict) -> bool:
    return (p["R_s"] > 0
            and p["R_sh_ref"] > 100
            and 1e-14 < p["I_o_ref"] < 1e-5
            and p["a_ref"] > 0
            and p["I_L_ref"] > 0)


def _fit_desoto_multistart(v_mp, i_mp, v_oc, i_sc, alpha_sc, beta_voc,
                           celulas_serie) -> dict | None:
    """
    fit_desoto com varredura de chutes iniciais.

    O solver do pvlib ('hybr', sem restrição de sinal) diverge ou converge
    para R_s negativo com o chute padrão em boa parte dos módulos modernos
    de alta potência. Varremos o espaço de partida até cair numa solução
    fisicamente válida.

    Ordem dos chutes: do mais provável para o menos.
    """
    import warnings
    from pvlib.ivtools import sdm

    # a_ref = n · Ns · k·T/q ; k·T/q ≈ 0,02569 V a 25 °C
    vth = 0.025693 * celulas_serie
    chutes = []
    for n in (1.0, 1.05, 1.1, 1.2, 1.3, 1.4):
        for rs0 in (0.2, 0.35, 0.5):
            for rsh0 in (300.0, 600.0, 150.0, 1000.0):
                for io0 in (1e-11, 1e-10, 1e-9, 1e-12):
                    chutes.append({"a_0": n * vth, "Rs_0": rs0,
                                   "Rsh_0": rsh0, "Io_0": io0})

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        for chute in chutes:
            try:
                p, _ = sdm.fit_desoto(
                    v_mp=v_mp, i_mp=i_mp, v_oc=v_oc, i_sc=i_sc,
                    alpha_sc=alpha_sc, beta_voc=beta_voc,
                    cells_in_series=celulas_serie, init_guess=chute,
                )
            except (RuntimeError, ValueError, FloatingPointError):
                continue
            if _fisicamente_valido(p):
                return {k: float(v) for k, v in p.items()}
    return None


def ajustar_desoto(nome: str, p_nom: float, v_mp: float, i_mp: float,
                   v_oc: float, i_sc: float, celulas_serie: int,
                   alpha_sc_pct: float, beta_voc_pct: float,
                   gamma_pmp_pct: float = -0.35,
                   fabricante: str = "", area: float = 0.0,
                   origem: str = "datasheet") -> Modulo:
    """
    Ajusta o modelo De Soto a partir dos dados de placa.

    Coeficientes térmicos entram em %/°C (como vêm no datasheet) e são
    convertidos aqui para absolutos, que é o que o pvlib espera.

    Erro típico contra um PAN medido: 1–2 % no anual, concentrado em
    baixa irradiância e ângulos altos.
    """
    from pvlib.ivtools import sdm

    alpha_sc = alpha_sc_pct / 100.0 * i_sc      # A/°C
    beta_voc = beta_voc_pct / 100.0 * v_oc      # V/°C

    # Consistência antes de tentar ajustar
    if not (v_mp < v_oc and i_mp < i_sc):
        raise ValueError(
            f"'{nome}': Vmp deve ser < Voc e Imp < Isc "
            f"(recebido Vmp={v_mp}, Voc={v_oc}, Imp={i_mp}, Isc={i_sc})"
        )
    if beta_voc >= 0:
        raise ValueError(
            f"'{nome}': beta_voc deve ser negativo "
            f"(recebido {beta_voc_pct} %/°C)"
        )

    # Voc por célula: silício cristalino fica entre ~0,55 e ~0,78 V em STC.
    # Fora disso, celulas_serie está errado — e o ajuste até converge para
    # algo numericamente válido, mas fisicamente sem sentido. Barra aqui.
    v_cel = v_oc / celulas_serie
    if not (0.50 <= v_cel <= 0.80):
        dica = ""
        if v_cel < 0.50:
            n_prov = round(v_oc / 0.68)
            dica = (f" Módulo de meia-célula? {celulas_serie} meias-células "
                    f"= {celulas_serie // 2} em série. "
                    f"Pelo Voc, o provável é ~{n_prov}.")
        else:
            n_prov = round(v_oc / 0.68)
            dica = f" Pelo Voc, o provável é ~{n_prov} células em série."
        raise ValueError(
            f"'{nome}': Voc/célula = {v_cel:.3f} V com celulas_serie="
            f"{celulas_serie}. Esperado 0,55–0,78 V para silício.{dica}"
        )

    ajuste = _fit_desoto_multistart(
        v_mp, i_mp, v_oc, i_sc, alpha_sc, beta_voc, celulas_serie)

    if ajuste is None:
        v_cel = v_oc / celulas_serie if celulas_serie else 0
        dica = ""
        if v_cel > 0.78:
            dica = (f"\n  Voc/célula = {v_cel:.3f} V, alto demais para silício. "
                    f"Módulo de meia-célula? 144 meias-células = 72 em série.")
        elif v_cel < 0.50:
            dica = (f"\n  Voc/célula = {v_cel:.3f} V, baixo demais. "
                    f"Confira celulas_serie.")
        raise ValueError(
            f"Ajuste De Soto de '{nome}' não convergeu para solução física "
            f"em nenhum dos chutes iniciais testados." + dica
            + "\n  Confira as unidades: alpha_sc e beta_voc em %/°C, "
            "Vmp/Voc em V, Imp/Isc em A."
        )

    p_calc = v_mp * i_mp
    if abs(p_calc - p_nom) / p_nom > 0.03:
        import warnings
        warnings.warn(
            f"'{nome}': Vmp×Imp = {p_calc:.0f} W difere de p_nom = {p_nom:.0f} W "
            f"em {abs(p_calc-p_nom)/p_nom*100:.1f} %. Confira o datasheet."
        )

    return Modulo(
        nome=nome, fabricante=fabricante, modelo_dc="desoto", origem=origem,
        p_nom=p_nom, v_mp=v_mp, i_mp=i_mp, v_oc=v_oc, i_sc=i_sc,
        alpha_sc=alpha_sc, beta_voc=beta_voc,
        gamma_pmp=gamma_pmp_pct / 100.0,
        celulas_serie=celulas_serie, area=area,
        params={k: float(v) for k, v in ajuste.items()},
    )


# ------------------------------------------------------------ parser PAN

def _linhas_pan(texto: str) -> dict:
    """PAN é texto key=value com indentação hierárquica. Achatamos."""
    dados = {}
    for linha in texto.splitlines():
        if "=" not in linha:
            continue
        chave, _, valor = linha.partition("=")
        dados[chave.strip()] = valor.strip()
    return dados


def ler_pan(caminho: str | Path) -> Modulo:
    """
    Lê um arquivo .PAN do PVsyst.

    Os PAN que acompanham o PVsyst são da PVsyst SA / dos fabricantes.
    Use os que você tem licença para usar; não redistribua a base deles.
    """
    texto = Path(caminho).read_text(encoding="latin-1", errors="ignore")
    d = _linhas_pan(texto)

    def num(chave, padrao=0.0):
        v = d.get(chave)
        if v is None:
            return padrao
        try:
            return float(re.sub(r"[^0-9eE\-\+\.]", "", v))
        except ValueError:
            return padrao

    ncs = int(num("NCelS", 0))
    i_sc = num("Isc")
    v_oc = num("Voc")

    # muI vem em mA/°C, muVoc em mV/°C
    alpha_sc = num("muISC") / 1000.0
    beta_voc = num("muVocSpec") / 1000.0

    mod = Modulo(
        nome=d.get("Model", Path(caminho).stem),
        fabricante=d.get("Manufacturer", ""),
        modelo_dc="pvsyst",
        origem="PAN",
        p_nom=num("PNom"),
        v_mp=num("Vmp"), i_mp=num("Imp"), v_oc=v_oc, i_sc=i_sc,
        alpha_sc=alpha_sc, beta_voc=beta_voc,
        gamma_pmp=num("muPmpReq", -0.35) / 100.0,
        celulas_serie=ncs,
        area=num("Width") * num("Height"),
        iam_b0=0.05,
    )
    mod.params = {
        "I_L_ref": num("IL_ref", i_sc),
        "I_o_ref": num("Io_ref", 1e-10),
        "R_s": num("RSerie"),
        "R_sh_ref": num("RShunt"),
        "R_sh_0": num("Rp_0", num("RShunt") * 4),
        "R_sh_exp": num("Rp_Exp", 5.5),
        "gamma_ref": num("Gamma", 1.0),
        "mu_gamma": num("muGamma", 0.0003),
        "cells_in_series": ncs,
        "alpha_sc": alpha_sc,
        "EgRef": 1.121,
    }
    # PAN sem parâmetros de diodo utilizáveis: cai para De Soto
    if mod.params["I_o_ref"] <= 0 or mod.params["R_sh_ref"] <= 0:
        return ajustar_desoto(
            mod.nome, mod.p_nom, mod.v_mp, mod.i_mp, mod.v_oc, mod.i_sc,
            ncs, alpha_sc / i_sc * 100 if i_sc else 0.05,
            beta_voc / v_oc * 100 if v_oc else -0.28,
            mod.gamma_pmp * 100, mod.fabricante, mod.area, origem="PAN (ajustado)",
        )
    return mod


# ================================================================ Inversor

@dataclass
class Inversor:
    nome: str
    fabricante: str = ""
    origem: str = "datasheet"
    p_ac_nom: float = 0.0              # W  saída nominal
    p_dc_max: float = 0.0              # W  entrada máxima
    v_mppt_min: float = 0.0
    v_mppt_max: float = 0.0
    v_dc_max: float = 0.0
    eta_nom: float = 0.97              # eficiência ponderada (euro ou CEC)
    eta_max: float = 0.98
    n_mppt: int = 2
    curva: list | None = None          # [(fração de carga, eta)] se disponível

    def eficiencia(self, p_dc_frac):
        """
        Eficiência em função da carga.

        Sem curva medida, usa o modelo PVWatts (Driesse), que reproduz o
        joelho em baixa carga a partir de um único ponto. É aproximação:
        erro de 0,5–1 % no anual contra a curva real do OND.
        """
        p_dc_frac = np.asarray(p_dc_frac, dtype=float)
        if self.curva:
            x = np.array([c[0] for c in self.curva])
            y = np.array([c[1] for c in self.curva])
            ordem = np.argsort(x)
            return np.interp(p_dc_frac, x[ordem], y[ordem])
        # PVWatts: eta/eta_nom = -0.0162*x - 0.0059/x + 0.9858
        x = np.clip(p_dc_frac, 1e-3, None)
        rel = -0.0162 * x - 0.0059 / x + 0.9858
        return np.clip(rel, 0, 1) * self.eta_nom


def ler_ond(caminho: str | Path) -> Inversor:
    """Lê um .OND do PVsyst. Extrai nominais e a curva de eficiência."""
    texto = Path(caminho).read_text(encoding="latin-1", errors="ignore")
    d = _linhas_pan(texto)

    def num(chave, padrao=0.0):
        v = d.get(chave)
        if v is None:
            return padrao
        try:
            return float(re.sub(r"[^0-9eE\-\+\.]", "", v))
        except ValueError:
            return padrao

    inv = Inversor(
        nome=d.get("Model", Path(caminho).stem),
        fabricante=d.get("Manufacturer", ""),
        origem="OND",
        p_ac_nom=num("PNomConv") * 1000 if num("PNomConv") < 1000 else num("PNomConv"),
        p_dc_max=num("PMaxDC") * 1000 if num("PMaxDC") < 1000 else num("PMaxDC"),
        v_mppt_min=num("VMppMin"), v_mppt_max=num("VMPPMax"),
        v_dc_max=num("VAbsMax"),
        eta_max=num("EfficMax", 98.0) / 100.0,
        eta_nom=num("EfficEuro", 97.0) / 100.0,
        n_mppt=int(num("NbMPPT", 2)) or 2,
    )

    # Curva: linhas "Point_1=  1234.0 , 0.9123"
    pontos = []
    for chave, valor in d.items():
        if chave.lower().startswith("point_") and "," in valor:
            try:
                pdc, eta = [float(p.strip()) for p in valor.split(",")[:2]]
                pontos.append((pdc, eta))
            except ValueError:
                continue
    if pontos and inv.p_ac_nom > 0:
        pontos.sort()
        inv.curva = [(p / inv.p_ac_nom, e if e <= 1 else e / 100)
                     for p, e in pontos]
    return inv


# ================================================================ Banco

class Banco:
    """SQLite local. Mesmo esquema venha o componente de onde vier."""

    def __init__(self, caminho: str = "componentes.db"):
        self.con = sqlite3.connect(caminho)
        self.con.executescript("""
            CREATE TABLE IF NOT EXISTS modulos (
                nome TEXT PRIMARY KEY, fabricante TEXT, origem TEXT,
                p_nom REAL, json TEXT);
            CREATE TABLE IF NOT EXISTS inversores (
                nome TEXT PRIMARY KEY, fabricante TEXT, origem TEXT,
                p_ac_nom REAL, json TEXT);
        """)
        self.con.commit()

    def salvar_modulo(self, m: Modulo):
        self.con.execute(
            "INSERT OR REPLACE INTO modulos VALUES (?,?,?,?,?)",
            (m.nome, m.fabricante, m.origem, m.p_nom, json.dumps(asdict(m))),
        )
        self.con.commit()

    def salvar_inversor(self, i: Inversor):
        self.con.execute(
            "INSERT OR REPLACE INTO inversores VALUES (?,?,?,?,?)",
            (i.nome, i.fabricante, i.origem, i.p_ac_nom, json.dumps(asdict(i))),
        )
        self.con.commit()

    def modulo(self, nome: str) -> Modulo:
        r = self.con.execute(
            "SELECT json FROM modulos WHERE nome=?", (nome,)).fetchone()
        if not r:
            raise KeyError(f"Módulo '{nome}' não está no banco")
        return Modulo(**json.loads(r[0]))

    def inversor(self, nome: str) -> Inversor:
        r = self.con.execute(
            "SELECT json FROM inversores WHERE nome=?", (nome,)).fetchone()
        if not r:
            raise KeyError(f"Inversor '{nome}' não está no banco")
        return Inversor(**json.loads(r[0]))

    def listar_modulos(self):
        return self.con.execute(
            "SELECT nome, fabricante, p_nom, origem FROM modulos "
            "ORDER BY fabricante, p_nom").fetchall()

    def listar_inversores(self):
        return self.con.execute(
            "SELECT nome, fabricante, p_ac_nom, origem FROM inversores "
            "ORDER BY fabricante, p_ac_nom").fetchall()


# ============================================================ INMETRO

def importar_inmetro(caminho_csv: str, banco: Banco) -> int:
    """
    HOOK — implementar conforme o layout da tabela que você baixar.

    As tabelas do INMETRO (Portaria 140/2022) trazem os dados de placa
    medidos em ensaio. Não trazem Rs, Rsh, IAM nem comportamento em baixa
    irradiância — por isso cada linha vira um ajuste De Soto, com
    origem='inmetro' para você lembrar disso depois.

    Mapeie as colunas do CSV para ajustar_desoto() e chame banco.salvar_modulo().
    """
    raise NotImplementedError("Mapeie as colunas da tabela INMETRO aqui.")
