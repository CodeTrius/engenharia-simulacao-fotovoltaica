"""
Motor de simulação.

Pipeline explícito, uma etapa por vez, com todas as variáveis intermediárias
preservadas. É de propósito: quando o número anual sair errado, você precisa
saber em qual etapa ele torceu.

    GHI ─┬─> POA ──> POA efetiva ──> T célula ──> P mpp ──> P array ──> P AC
         └─ sombreamento entre fileiras (só em solo)
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd
import pvlib

from .componentes import Modulo, Inversor


# ================================================================ Entradas

@dataclass
class Local:
    nome: str = ""
    latitude: float = -23.45
    longitude: float = -46.53
    altitude: float = 760.0
    tz: str = "Etc/GMT+3"
    albedo: float = 0.20


@dataclass
class Arranjo:
    """
    montagem = 'telhado'  -> transposição Perez, sem sombreamento entre fileiras
    montagem = 'solo'     -> infinite sheds, com sombreamento entre fileiras
    """
    montagem: str = "telhado"
    inclinacao: float = 20.0           # graus
    azimute: float = 0.0               # 0 = Norte, 90 = Leste, 180 = Sul
    modulos_serie: int = 10
    strings: int = 2

    # só em solo
    gcr: float = 0.35                  # razão de cobertura (largura / passo)
    altura: float = 1.5                # m, centro da mesa ao solo
    largura_mesa: float = 2.0          # m, no sentido da inclinação


@dataclass
class Perdas:
    """
    Frações. Valores iniciais são defaults de mercado — troque pelos seus
    quando tiver medição.
    """
    sujeira: float = 0.03              # 3 % — sobe muito em região de poeira
    mismatch: float = 0.02
    cabeamento_cc: float = 0.015
    cabeamento_ca: float = 0.01
    lid: float = 0.015                 # degradação induzida por luz, 1º ano
    indisponibilidade: float = 0.005
    transformador: float = 0.0         # use em usina com trafo


@dataclass
class Projeto:
    local: Local = field(default_factory=Local)
    arranjo: Arranjo = field(default_factory=Arranjo)
    perdas: Perdas = field(default_factory=Perdas)
    modulo: Modulo = None
    inversor: Inversor = None
    n_inversores: int = 1

    @property
    def p_cc_kwp(self) -> float:
        return (self.modulo.p_nom * self.arranjo.modulos_serie
                * self.arranjo.strings * self.n_inversores / 1000)

    @property
    def p_ca_kw(self) -> float:
        return self.inversor.p_ac_nom * self.n_inversores / 1000

    @property
    def fdi(self) -> float:
        """Fator de dimensionamento do inversor (CC/CA)."""
        return self.p_cc_kwp / self.p_ca_kw if self.p_ca_kw else float("nan")


# ================================================================ Simulação

def simular(projeto: Projeto, meteo: pd.DataFrame) -> pd.DataFrame:
    """
    Roda o ano. Devolve DataFrame horário com todas as etapas.

    Colunas de saída (as que interessam):
        ghi, poa_global, poa_efetiva  [W/m2]
        temp_cel                       [°C]
        p_mpp_cc                       [W]  antes das perdas
        p_cc                           [W]  depois das perdas CC
        p_ca                           [W]  entregue na rede
    """
    loc = pvlib.location.Location(
        projeto.local.latitude, projeto.local.longitude,
        tz=projeto.local.tz, altitude=projeto.local.altitude,
        name=projeto.local.nome,
    )
    arr = projeto.arranjo
    mod = projeto.modulo
    inv = projeto.inversor

    # -- 1. posição solar --------------------------------------------------
    # meio do intervalo: irradiância horária representa a média da hora
    idx_meio = meteo.index - pd.Timedelta(minutes=30)
    sp = loc.get_solarposition(idx_meio)
    sp.index = meteo.index

    dni_extra = pvlib.irradiance.get_extra_radiation(meteo.index)
    airmass = loc.get_airmass(solar_position=sp)["airmass_relative"]

    aoi = pvlib.irradiance.aoi(
        arr.inclinacao, arr.azimute, sp["apparent_zenith"], sp["azimuth"])

    # -- 2. plano dos módulos ---------------------------------------------
    if arr.montagem == "solo":
        passo = arr.largura_mesa / arr.gcr
        sheds = pvlib.bifacial.infinite_sheds.get_irradiance(
            surface_tilt=arr.inclinacao, surface_azimuth=arr.azimute,
            solar_zenith=sp["apparent_zenith"], solar_azimuth=sp["azimuth"],
            gcr=arr.gcr, height=arr.altura, pitch=passo,
            ghi=meteo["ghi"], dhi=meteo["dhi"], dni=meteo["dni"],
            albedo=projeto.local.albedo,
            model="haydavies", dni_extra=dni_extra,
            bifaciality=0.0,          # monofacial nesta versão
        )
        poa_direto = sheds["poa_front_direct"]
        poa_difuso = sheds["poa_front_diffuse"]
        poa_global = sheds["poa_front"]
    else:
        total = pvlib.irradiance.get_total_irradiance(
            arr.inclinacao, arr.azimute,
            sp["apparent_zenith"], sp["azimuth"],
            dni=meteo["dni"], ghi=meteo["ghi"], dhi=meteo["dhi"],
            dni_extra=dni_extra, airmass=airmass,
            albedo=projeto.local.albedo, model="perez",
        )
        poa_direto = total["poa_direct"]
        poa_difuso = total["poa_diffuse"]
        poa_global = total["poa_global"]

    poa_global = poa_global.fillna(0.0).clip(lower=0)
    poa_direto = poa_direto.fillna(0.0).clip(lower=0)
    poa_difuso = poa_difuso.fillna(0.0).clip(lower=0)

    # -- 3. IAM ------------------------------------------------------------
    iam_dir = pvlib.iam.ashrae(aoi, b=mod.iam_b0).fillna(0.0)
    iam_dif = float(pvlib.iam.marion_diffuse(
        "ashrae", arr.inclinacao, b=mod.iam_b0)["sky"])

    poa_efetiva = (poa_direto * iam_dir + poa_difuso * iam_dif).clip(lower=0)

    # sujeira entra aqui: é atenuação óptica, não perda elétrica
    poa_efetiva = poa_efetiva * (1 - projeto.perdas.sujeira)

    # -- 4. temperatura de célula -----------------------------------------
    temp_cel = pvlib.temperature.faiman(
        poa_global, meteo["temp_air"], meteo["wind_speed"],
        u0=mod.u0, u1=mod.u1,
    )

    # -- 5. ponto de máxima potência --------------------------------------
    # Resolve só onde há luz. Abaixo de 1 W/m2 o diodo não tem solução
    # numérica estável e a energia é nula de qualquer forma.
    ativo = poa_efetiva > 1.0
    p = mod.params

    p_mpp_mod = pd.Series(0.0, index=meteo.index)
    v_mpp_mod = pd.Series(0.0, index=meteo.index)

    if ativo.any():
        g = poa_efetiva[ativo]
        t = temp_cel[ativo]

        if mod.modelo_dc == "pvsyst":
            args = pvlib.pvsystem.calcparams_pvsyst(
                g, t,
                alpha_sc=p["alpha_sc"], gamma_ref=p["gamma_ref"],
                mu_gamma=p["mu_gamma"], I_L_ref=p["I_L_ref"],
                I_o_ref=p["I_o_ref"], R_sh_ref=p["R_sh_ref"],
                R_sh_0=p["R_sh_0"], R_s=p["R_s"],
                cells_in_series=p["cells_in_series"],
                R_sh_exp=p.get("R_sh_exp", 5.5), EgRef=p.get("EgRef", 1.121),
            )
        else:
            args = pvlib.pvsystem.calcparams_desoto(
                g, t,
                alpha_sc=p["alpha_sc"], a_ref=p["a_ref"],
                I_L_ref=p["I_L_ref"], I_o_ref=p["I_o_ref"],
                R_sh_ref=p["R_sh_ref"], R_s=p["R_s"],
                EgRef=p.get("EgRef", 1.121), dEgdT=p.get("dEgdT", -0.0002677),
            )

        sd = pvlib.pvsystem.singlediode(*args, method="lambertw")
        p_mpp_mod.loc[ativo] = sd["p_mp"].fillna(0.0).clip(lower=0)
        v_mpp_mod.loc[ativo] = sd["v_mp"].fillna(0.0).clip(lower=0)

    n_mod = arr.modulos_serie * arr.strings
    p_mpp_cc = p_mpp_mod * n_mod
    v_mpp = v_mpp_mod * arr.modulos_serie

    # -- 6. perdas CC ------------------------------------------------------
    pd_ = projeto.perdas
    fator_cc = ((1 - pd_.mismatch) * (1 - pd_.cabeamento_cc)
                * (1 - pd_.lid) * (1 - pd_.indisponibilidade))
    p_cc = p_mpp_cc * fator_cc

    # -- 7. inversor -------------------------------------------------------
    p_dc_lim = inv.p_dc_max if inv.p_dc_max > 0 else inv.p_ac_nom * 1.5
    p_cc_inv = p_cc.clip(upper=p_dc_lim)          # limite de entrada CC

    frac = (p_cc_inv / inv.p_ac_nom).clip(lower=0)
    eta = pd.Series(inv.eficiencia(frac.to_numpy()), index=frac.index)

    p_ca_sem_clip = p_cc_inv * eta                # antes do limite de saída
    p_ca = p_ca_sem_clip.clip(upper=inv.p_ac_nom)  # depois

    # fora da janela de MPPT o inversor não opera
    fora = (v_mpp < inv.v_mppt_min) | (v_mpp > inv.v_mppt_max)
    if inv.v_mppt_min > 0:
        p_ca = p_ca.where(~fora, 0.0)

    p_ca = p_ca * (1 - pd_.cabeamento_ca) * (1 - pd_.transformador)

    # -- 8. múltiplos inversores ------------------------------------------
    n = projeto.n_inversores
    saida = pd.DataFrame({
        "ghi": meteo["ghi"],
        "dni": meteo["dni"],
        "dhi": meteo["dhi"],
        "temp_air": meteo["temp_air"],
        "poa_global": poa_global,
        "poa_efetiva": poa_efetiva,
        "temp_cel": temp_cel,
        "v_mpp": v_mpp,
        "p_mpp_cc": p_mpp_cc * n,
        "p_cc": p_cc * n,
        "p_ca_sem_clip": p_ca_sem_clip * n,
        "p_ca": p_ca * n,
    })
    return saida.fillna(0.0)


# ================================================================ Resumo

def resumo(projeto: Projeto, r: pd.DataFrame) -> dict:
    """Indicadores anuais. Passo horário assumido (1 W ≙ 1 Wh)."""
    e_ca = r["p_ca"].sum() / 1000                      # kWh, já com perdas CA
    e_cc = r["p_cc"].sum() / 1000
    e_ca_sc = r["p_ca_sem_clip"].sum() / 1000          # antes do limite de saída
    # p_ca no DataFrame já traz as perdas CA; reverte para isolar o clipping
    fca = (1 - projeto.perdas.cabeamento_ca) * (1 - projeto.perdas.transformador)
    e_ca_bruto = e_ca / fca if fca else e_ca
    e_mpp = r["p_mpp_cc"].sum() / 1000
    p_kwp = projeto.p_cc_kwp

    ghi_ano = r["ghi"].sum() / 1000                    # kWh/m2
    poa_ano = r["poa_global"].sum() / 1000
    poa_ef = r["poa_efetiva"].sum() / 1000

    yr = poa_ano                                        # yield de referência
    yf = e_ca / p_kwp if p_kwp else float("nan")        # yield final
    pr = yf / yr if yr else float("nan")

    return {
        "potencia_cc_kwp": round(p_kwp, 2),
        "potencia_ca_kw": round(projeto.p_ca_kw, 2),
        "fdi": round(projeto.fdi, 3),
        "ghi_anual_kwh_m2": round(ghi_ano, 1),
        "poa_anual_kwh_m2": round(poa_ano, 1),
        "ganho_transposicao_pct": round((poa_ano / ghi_ano - 1) * 100, 1) if ghi_ano else 0,
        "poa_efetiva_kwh_m2": round(poa_ef, 1),
        "energia_anual_kwh": round(e_ca, 0),
        "yield_especifico_kwh_kwp": round(yf, 0),
        "performance_ratio": round(pr, 3),
        "geracao_media_mensal_kwh": round(e_ca / 12, 0),
        "temp_celula_media_op": round(
            r.loc[r["poa_global"] > 50, "temp_cel"].mean(), 1),
        "perda_inversor_pct": round((1 - e_ca_sc / e_cc) * 100, 2) if e_cc else 0,
        "perda_clipping_pct": round((1 - e_ca_bruto / e_ca_sc) * 100, 2)
            if e_ca_sc else 0,
        "horas_operacao": int((r["p_ca"] > 0).sum()),
    }


def mensal(r: pd.DataFrame) -> pd.DataFrame:
    """Balanço mês a mês."""
    m = pd.DataFrame({
        "GHI (kWh/m²)": r["ghi"].resample("MS").sum() / 1000,
        "POA (kWh/m²)": r["poa_global"].resample("MS").sum() / 1000,
        "Energia (kWh)": r["p_ca"].resample("MS").sum() / 1000,
        "T célula méd. (°C)": r.loc[r["poa_global"] > 50, "temp_cel"]
            .resample("MS").mean(),
    })
    nomes = ["Jan", "Fev", "Mar", "Abr", "Mai", "Jun",
             "Jul", "Ago", "Set", "Out", "Nov", "Dez"]
    multi_ano = m.index.year.nunique() > 1
    m.index = [f"{nomes[t.month - 1]}/{t.year}" if multi_ano else nomes[t.month - 1]
               for t in m.index]
    return m.round(1)


def cascata_perdas(projeto: Projeto, r: pd.DataFrame) -> pd.DataFrame:
    """
    Diagrama de perdas: de POA até a rede.

    Cada linha é a energia que sobrou depois daquela etapa. É aqui que
    você descobre onde o modelo está mentindo.
    """
    poa = r["poa_global"].sum() / 1000
    poa_ef = r["poa_efetiva"].sum() / 1000
    e_mpp = r["p_mpp_cc"].sum() / 1000
    e_cc = r["p_cc"].sum() / 1000
    e_ca = r["p_ca"].sum() / 1000

    area = projeto.modulo.area or 0
    n_mod = (projeto.arranjo.modulos_serie * projeto.arranjo.strings
             * projeto.n_inversores)
    area_total = area * n_mod

    linhas = []
    if area_total > 0:
        e_poa = poa * area_total
        e_poa_ef = poa_ef * area_total
        linhas += [
            ("Irradiação no plano dos módulos", e_poa, 0.0),
            ("após IAM e sujeira", e_poa_ef, (e_poa_ef / e_poa - 1) * 100),
        ]
        base = e_poa_ef
    else:
        base = None

    linhas += [
        ("Energia no ponto de máxima potência", e_mpp,
         (e_mpp / base - 1) * 100 if base else 0.0),
        ("após perdas CC (mismatch, cabo, LID)", e_cc, (e_cc / e_mpp - 1) * 100),
        ("Energia entregue à rede", e_ca, (e_ca / e_cc - 1) * 100),
    ]

    return pd.DataFrame(linhas, columns=["Etapa", "Energia (kWh)", "Δ (%)"]).round(1)
