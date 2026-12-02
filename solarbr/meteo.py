"""
Ingestão de dados meteorológicos.

Fonte primária de irradiância: LABREN/INPE (Atlas Brasileiro de Energia Solar).
Temperatura e vento: INMET (estações automáticas).
PVGIS entra como fonte provisória enquanto o pipeline LABREN não está pronto.

Todas as funções devolvem um DataFrame com índice datetime tz-aware e colunas:
    ghi, dni, dhi  [W/m2]
    temp_air       [°C]
    wind_speed     [m/s]
"""

from __future__ import annotations

import numpy as np
import pandas as pd

COLUNAS = ["ghi", "dni", "dhi", "temp_air", "wind_speed"]

# Fusos por UF. Municípios do Acre e oeste do Amazonas usam -05.
FUSO_UF = {
    "AC": "Etc/GMT+5",
    "AM": "Etc/GMT+4", "RR": "Etc/GMT+4", "RO": "Etc/GMT+4",
    "MT": "Etc/GMT+4", "MS": "Etc/GMT+4",
    "FN": "Etc/GMT+2",  # Fernando de Noronha
}
FUSO_PADRAO = "Etc/GMT+3"


def fuso_de(uf: str) -> str:
    """Fuso IANA a partir da UF. Etc/GMT+3 = UTC-3 (sinal invertido, é da norma)."""
    return FUSO_UF.get(uf.upper(), FUSO_PADRAO)


# ---------------------------------------------------------------- PVGIS

def carregar_pvgis(lat: float, lon: float, tz: str = FUSO_PADRAO) -> pd.DataFrame:
    """
    TMY do PVGIS. Exige internet.

    Cobertura no Brasil vem do NSRDB/GOES. Serve para destravar o
    desenvolvimento; troque por LABREN quando o parser estiver pronto.
    """
    import pvlib

    dados, _, _, _ = pvlib.iotools.get_pvgis_tmy(
        lat, lon, map_variables=True, outputformat="csv"
    )
    dados = dados.rename(columns={"temp_air": "temp_air", "wind_speed": "wind_speed"})
    dados = dados[["ghi", "dni", "dhi", "temp_air", "wind_speed"]]
    dados.index = dados.index.tz_convert(tz)
    return dados.sort_index()


# ---------------------------------------------------------------- LABREN

def carregar_labren(caminho_csv: str, lat: float, lon: float,
                    tz: str = FUSO_PADRAO) -> pd.DataFrame:
    """
    HOOK — implementar.

    O Atlas Brasileiro (LABREN/INPE) publica grade de médias mensais e diárias
    de GHI/DNI/DIF, não série horária. Para chegar em 8760 passos:

      1. localizar o ponto de grade mais próximo de (lat, lon)
      2. gerar série diária sintética a partir das médias mensais
         (Aguiar & Collares-Pereira, matrizes de Markov de Kt)
      3. desagregar diário -> horário (perfil de Kt, Collares-Pereira & Rabl)
      4. decompor GHI em DNI/DIF só se o Atlas não trouxer separado

    Enquanto isso não existir, use carregar_pvgis.
    """
    raise NotImplementedError(
        "Parser LABREN pendente. Use carregar_pvgis() ou carregar_csv()."
    )


# ---------------------------------------------------------------- INMET

def carregar_inmet(caminho_csv: str, tz: str = FUSO_PADRAO) -> pd.DataFrame:
    """
    Lê CSV horário de estação automática do INMET (portal de dados históricos).

    Devolve só temp_air e wind_speed — é para isso que o INMET presta.
    A maioria das estações não mede irradiância, e as que medem trazem
    lacunas frequentes e nenhuma separação difusa/direta.

    Formato: cabeçalho de 8 linhas com metadados, separador ';', decimal ','.
    Os nomes de coluna mudam entre anos — confira antes de confiar.
    """
    bruto = pd.read_csv(
        caminho_csv, sep=";", decimal=",", skiprows=8,
        encoding="latin-1", na_values=[-9999, "-9999"],
    )
    cols = {c.lower(): c for c in bruto.columns}

    def achar(*chaves):
        for lc, orig in cols.items():
            if all(k in lc for k in chaves):
                return orig
        return None

    c_data = achar("data")
    c_hora = achar("hora")
    c_temp = achar("temperatura", "ar") or achar("temp", "bulbo")
    c_vento = achar("vento", "velocidade")

    faltando = [n for n, c in
                [("data", c_data), ("hora", c_hora),
                 ("temperatura", c_temp), ("vento", c_vento)] if c is None]
    if faltando:
        raise ValueError(
            f"Colunas não encontradas no CSV do INMET: {faltando}. "
            f"Disponíveis: {list(bruto.columns)}"
        )

    horas = bruto[c_hora].astype(str).str.extract(r"(\d{2})")[0]
    idx = pd.to_datetime(
        bruto[c_data].astype(str).str.replace("/", "-") + " " + horas + ":00",
        format="mixed", dayfirst=False,
    )

    df = pd.DataFrame(
        {"temp_air": pd.to_numeric(bruto[c_temp], errors="coerce"),
         "wind_speed": pd.to_numeric(bruto[c_vento], errors="coerce")},
        index=idx,
    )
    # INMET publica em UTC
    df.index = df.index.tz_localize("UTC").tz_convert(tz)
    return df.sort_index()


# ---------------------------------------------------------------- genérico

def carregar_csv(caminho: str, tz: str = FUSO_PADRAO) -> pd.DataFrame:
    """CSV próprio com as colunas de COLUNAS e uma coluna de data/hora."""
    df = pd.read_csv(caminho, index_col=0, parse_dates=True)
    if df.index.tz is None:
        df.index = df.index.tz_localize(tz)
    else:
        df.index = df.index.tz_convert(tz)
    faltando = [c for c in COLUNAS if c not in df.columns]
    if faltando:
        raise ValueError(f"Colunas faltando: {faltando}")
    return df[COLUNAS].sort_index()


# ---------------------------------------------------------------- utilidades

def combinar(irradiancia: pd.DataFrame, meteorologia: pd.DataFrame) -> pd.DataFrame:
    """
    Junta irradiância de uma fonte (LABREN) com temperatura/vento de outra (INMET).

    Reindexa a meteorologia sobre o índice da irradiância e interpola vãos
    de até 3 h. Vãos maiores viram NaN de propósito — para você ver o buraco
    em vez de simular em cima de dado inventado.
    """
    m = meteorologia.reindex(
        irradiancia.index.union(meteorologia.index)
    ).interpolate(method="time", limit=3).reindex(irradiancia.index)

    saida = irradiancia[["ghi", "dni", "dhi"]].copy()
    saida["temp_air"] = m["temp_air"]
    saida["wind_speed"] = m["wind_speed"]
    return saida


def diagnosticar(df: pd.DataFrame) -> dict:
    """Checagens mínimas antes de simular. Rode sempre em série nova."""
    horas = len(df)
    diag = {
        "linhas": horas,
        "inicio": str(df.index[0]),
        "fim": str(df.index[-1]),
        "fuso": str(df.index.tz),
        "lacunas": {c: int(df[c].isna().sum()) for c in df.columns},
        "ghi_anual_kwh_m2": round(df["ghi"].sum() / 1000, 1),
    }
    alertas = []
    if horas not in (8760, 8784):
        alertas.append(f"{horas} linhas — esperado 8760 (ou 8784 em bissexto)")
    if (df["ghi"] < 0).any():
        alertas.append("GHI negativo")
    if (df["ghi"] > 1400).any():
        alertas.append("GHI > 1400 W/m2 — provável erro de sensor")
    if df["ghi"].sum() == 0:
        alertas.append("GHI todo zero")
    # coerência do fechamento GHI ≈ DHI + DNI·cos(z) não é checada aqui:
    # precisa da posição solar, fica no motor.
    soma = df[["ghi", "dni", "dhi"]].sum()
    if soma["dhi"] > soma["ghi"]:
        alertas.append("DHI anual > GHI anual — colunas provavelmente trocadas")
    diag["alertas"] = alertas
    return diag


# ---------------------------------------------------------------- sintético

def serie_sintetica(lat: float, lon: float, tz: str = FUSO_PADRAO,
                    ano: int = 2023, ghi_alvo: float = 1900.0,
                    semente: int = 42) -> pd.DataFrame:
    """
    Série de teste, gerada por céu-claro com nebulosidade aleatória.

    Serve para testar o código sem internet. NÃO use para dimensionar nada.
    """
    import pvlib

    idx = pd.date_range(f"{ano}-01-01", f"{ano}-12-31 23:00",
                        freq="h", tz=tz)
    loc = pvlib.location.Location(lat, lon, tz=tz)
    cc = loc.get_clearsky(idx, model="ineichen")

    rng = np.random.default_rng(semente)
    # Kt diário persistente + ruído horário
    kt_dia = np.clip(rng.normal(0.72, 0.16, size=366), 0.15, 1.0)
    kt = pd.Series(kt_dia[idx.dayofyear - 1], index=idx)
    kt = kt * np.clip(rng.normal(1.0, 0.10, size=len(idx)), 0.3, 1.15)
    kt = kt.clip(0.05, 1.0)

    ghi = cc["ghi"] * kt
    escala = ghi_alvo * 1000 / max(ghi.sum(), 1e-9)
    ghi = ghi * escala

    sp = loc.get_solarposition(idx)
    erbs = pvlib.irradiance.erbs(ghi, sp["zenith"], idx)

    df = pd.DataFrame({
        "ghi": ghi,
        "dni": erbs["dni"].fillna(0.0),
        "dhi": erbs["dhi"].fillna(0.0),
    })
    doy = idx.dayofyear.to_numpy()
    hr = idx.hour.to_numpy()
    df["temp_air"] = (
        25 - 4 * np.cos(2 * np.pi * (doy - 20) / 365)
        - 5 * np.cos(2 * np.pi * (hr - 15) / 24)
        + rng.normal(0, 1.2, len(idx))
    )
    df["wind_speed"] = np.clip(rng.gamma(2.0, 1.0, len(idx)), 0.2, 15.0)
    return df[COLUNAS]
