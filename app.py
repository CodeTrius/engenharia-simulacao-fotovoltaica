"""
solarbr — interface local.

Rodar:  streamlit run app.py
"""

import io

import pandas as pd
import streamlit as st

from solarbr import meteo, componentes as cp, motor as mt

st.set_page_config(page_title="solarbr", layout="wide")

CAPITAIS = {
    "São Paulo, SP": (-23.55, -46.63, 760, "SP"),
    "Rio de Janeiro, RJ": (-22.91, -43.17, 10, "RJ"),
    "Belo Horizonte, MG": (-19.92, -43.94, 850, "MG"),
    "Brasília, DF": (-15.78, -47.93, 1100, "DF"),
    "Curitiba, PR": (-25.43, -49.27, 930, "PR"),
    "Porto Alegre, RS": (-30.03, -51.23, 10, "RS"),
    "Salvador, BA": (-12.97, -38.51, 8, "BA"),
    "Recife, PE": (-8.05, -34.88, 10, "PE"),
    "Fortaleza, CE": (-3.73, -38.52, 20, "CE"),
    "Petrolina, PE": (-9.39, -40.50, 376, "PE"),
    "Manaus, AM": (-3.12, -60.02, 90, "AM"),
    "Goiânia, GO": (-16.69, -49.26, 750, "GO"),
    "Cuiabá, MT": (-15.60, -56.10, 180, "MT"),
    "Guarulhos, SP": (-23.45, -46.53, 760, "SP"),
}


# ---------------------------------------------------------------- cache

@st.cache_data(show_spinner=False)
def _meteo_pvgis(lat, lon, tz):
    return meteo.carregar_pvgis(lat, lon, tz)


@st.cache_data(show_spinner=False)
def _meteo_sintetica(lat, lon, tz, ghi):
    return meteo.serie_sintetica(lat, lon, tz, ghi_alvo=ghi)


@st.cache_data(show_spinner=False)
def _ajustar(nome, p_nom, vmp, imp, voc, isc, ncs, a, b, g, area):
    m = cp.ajustar_desoto(nome, p_nom, vmp, imp, voc, isc, ncs, a, b, g,
                          area=area)
    return m


# ---------------------------------------------------------------- sidebar

st.sidebar.title("solarbr")
st.sidebar.caption("Simulação fotovoltaica — dados e regras do Brasil")

st.sidebar.header("Local")
cidade = st.sidebar.selectbox("Cidade", list(CAPITAIS) + ["Outra (coordenadas)"])
if cidade == "Outra (coordenadas)":
    lat = st.sidebar.number_input("Latitude", -34.0, 6.0, -23.55, 0.01, format="%.4f")
    lon = st.sidebar.number_input("Longitude", -74.0, -34.0, -46.63, 0.01, format="%.4f")
    alt = st.sidebar.number_input("Altitude (m)", 0, 3000, 760)
    uf = st.sidebar.text_input("UF", "SP")
    nome_local = f"{lat:.2f}, {lon:.2f}"
else:
    lat, lon, alt, uf = CAPITAIS[cidade]
    nome_local = cidade
tz = meteo.fuso_de(uf)
st.sidebar.caption(f"Fuso: {tz}")

st.sidebar.header("Dados meteorológicos")
fonte = st.sidebar.radio(
    "Fonte", ["PVGIS (internet)", "CSV próprio", "Sintética (só teste)"],
    help="LABREN é a fonte correta para o Brasil — parser ainda pendente.",
)

arquivo = None
ghi_alvo = 1800
if fonte == "CSV próprio":
    arquivo = st.sidebar.file_uploader("CSV horário", type="csv")
    st.sidebar.caption("Colunas: ghi, dni, dhi, temp_air, wind_speed + datetime no índice")
elif fonte == "Sintética (só teste)":
    ghi_alvo = st.sidebar.slider("GHI anual alvo (kWh/m²)", 1200, 2400, 1800, 50)
    st.sidebar.warning("Dado inventado. Não dimensione nada com isso.")

st.sidebar.header("Módulo")
mod_nome = st.sidebar.text_input("Modelo", "Genérico 550 W")
c1, c2 = st.sidebar.columns(2)
p_nom = c1.number_input("Pnom (W)", 50.0, 1000.0, 550.0, 5.0)
ncs = c2.number_input("Células em série", 24, 200, 72, 1,
                      help="Meia-célula: 144 meias = 72 em série")
v_mp = c1.number_input("Vmp (V)", 5.0, 100.0, 41.8, 0.1)
i_mp = c2.number_input("Imp (A)", 0.5, 30.0, 13.16, 0.01)
v_oc = c1.number_input("Voc (V)", 5.0, 120.0, 49.7, 0.1)
i_sc = c2.number_input("Isc (A)", 0.5, 32.0, 13.95, 0.01)
alpha = c1.number_input("α Isc (%/°C)", 0.0, 0.2, 0.045, 0.001, format="%.3f")
beta = c2.number_input("β Voc (%/°C)", -0.6, 0.0, -0.275, 0.005, format="%.3f")
gamma = c1.number_input("γ Pmp (%/°C)", -0.8, 0.0, -0.35, 0.01)
area_mod = c2.number_input("Área (m²)", 0.5, 5.0, 2.58, 0.01)

st.sidebar.header("Inversor")
inv_nome = st.sidebar.text_input("Modelo ", "Genérico 5 kW")
c3, c4 = st.sidebar.columns(2)
p_ac = c3.number_input("Pot. CA (kW)", 0.5, 500.0, 5.0, 0.5) * 1000
p_dc_max = c4.number_input("Pot. CC máx (kW)", 0.5, 800.0, 7.5, 0.5) * 1000
eta_nom = c3.number_input("η ponderada", 0.90, 0.995, 0.975, 0.001, format="%.3f")
v_min = c4.number_input("MPPT mín (V)", 0.0, 900.0, 80.0, 10.0)
v_max = c3.number_input("MPPT máx (V)", 100.0, 1500.0, 550.0, 10.0)
n_inv = c4.number_input("Nº inversores", 1, 200, 1)

st.sidebar.header("Arranjo")
montagem = st.sidebar.radio("Montagem", ["telhado", "solo"], horizontal=True)
c5, c6 = st.sidebar.columns(2)
incl = c5.slider("Inclinação (°)", 0, 60, 20)
azim = c6.slider("Azimute (°)", 0, 359, 0, help="0 = Norte · 90 = Leste · 180 = Sul")
n_serie = c5.number_input("Módulos por string", 1, 40, 10)
n_str = c6.number_input("Strings", 1, 200, 1)

gcr, altura_mesa, largura_mesa = 0.35, 1.5, 2.3
if montagem == "solo":
    gcr = st.sidebar.slider("GCR (largura / passo)", 0.15, 0.90, 0.35, 0.05)
    largura_mesa = st.sidebar.number_input("Largura da mesa (m)", 0.5, 12.0, 2.3, 0.1)
    altura_mesa = st.sidebar.number_input("Altura do centro (m)", 0.3, 5.0, 1.5, 0.1)
    st.sidebar.caption(f"Passo entre fileiras: {largura_mesa/gcr:.2f} m")

albedo = st.sidebar.slider("Albedo", 0.10, 0.50, 0.20, 0.01)

with st.sidebar.expander("Perdas"):
    sujeira = st.slider("Sujeira", 0.0, 0.15, 0.03, 0.005)
    mismatch = st.slider("Mismatch", 0.0, 0.08, 0.02, 0.005)
    cabo_cc = st.slider("Cabeamento CC", 0.0, 0.05, 0.015, 0.005)
    cabo_ca = st.slider("Cabeamento CA", 0.0, 0.05, 0.010, 0.005)
    lid = st.slider("LID", 0.0, 0.05, 0.015, 0.005)
    indisp = st.slider("Indisponibilidade", 0.0, 0.05, 0.005, 0.005)
    trafo = st.slider("Transformador", 0.0, 0.05, 0.0, 0.005)

rodar = st.sidebar.button("Simular", type="primary", use_container_width=True)


# ---------------------------------------------------------------- corpo

st.title("Simulação")

if not rodar:
    st.info("Configure o sistema na barra lateral e clique em **Simular**.")
    st.markdown(
        "**Estado desta versão**\n\n"
        "- Motor: transposição, IAM, térmico Faiman, diodo único, inversor — validado\n"
        "- Solo: sombreamento entre fileiras por *infinite sheds*\n"
        "- Pendente: parser LABREN, importador INMETRO, camada tarifária (Lei 14.300)\n"
    )
    st.stop()

# --- meteorologia
try:
    with st.spinner("Carregando série meteorológica..."):
        if fonte == "PVGIS (internet)":
            m = _meteo_pvgis(lat, lon, tz)
        elif fonte == "CSV próprio":
            if arquivo is None:
                st.error("Envie o CSV na barra lateral.")
                st.stop()
            m = meteo.carregar_csv(io.BytesIO(arquivo.getvalue()), tz)
        else:
            m = _meteo_sintetica(lat, lon, tz, ghi_alvo)
except Exception as e:
    st.error(f"Falha ao carregar dados: {e}")
    st.stop()

diag = meteo.diagnosticar(m)
if diag["alertas"]:
    for a in diag["alertas"]:
        st.warning(f"Dados: {a}")

# --- componentes
try:
    modulo = _ajustar(mod_nome, p_nom, v_mp, i_mp, v_oc, i_sc, int(ncs),
                      alpha, beta, gamma, area_mod)
except ValueError as e:
    st.error(str(e))
    st.stop()

inversor = cp.Inversor(
    nome=inv_nome, p_ac_nom=p_ac, p_dc_max=p_dc_max,
    v_mppt_min=v_min, v_mppt_max=v_max, eta_nom=eta_nom,
)

projeto = mt.Projeto(
    local=mt.Local(nome=nome_local, latitude=lat, longitude=lon,
                   altitude=alt, tz=tz, albedo=albedo),
    arranjo=mt.Arranjo(montagem=montagem, inclinacao=incl, azimute=azim,
                       modulos_serie=int(n_serie), strings=int(n_str),
                       gcr=gcr, altura=altura_mesa, largura_mesa=largura_mesa),
    perdas=mt.Perdas(sujeira=sujeira, mismatch=mismatch,
                     cabeamento_cc=cabo_cc, cabeamento_ca=cabo_ca,
                     lid=lid, indisponibilidade=indisp, transformador=trafo),
    modulo=modulo, inversor=inversor, n_inversores=int(n_inv),
)

with st.spinner("Simulando 8760 horas..."):
    r = mt.simular(projeto, m)
res = mt.resumo(projeto, r)

# --- avisos de dimensionamento
if projeto.fdi > 1.35:
    st.warning(f"FDI = {projeto.fdi:.2f}. Clipping alto esperado.")
elif projeto.fdi < 0.9:
    st.warning(f"FDI = {projeto.fdi:.2f}. Inversor superdimensionado — "
               "opera em carga baixa, onde a eficiência cai.")

v_oc_frio = v_oc * (1 + beta / 100 * (10 - 25)) * n_serie
if v_oc_frio > inversor.v_dc_max and inversor.v_dc_max > 0:
    st.error(f"Voc a 10 °C = {v_oc_frio:.0f} V ultrapassa a tensão máxima do inversor.")
elif v_oc_frio > v_max:
    st.warning(f"Voc a 10 °C = {v_oc_frio:.0f} V acima da janela de MPPT "
               f"({v_max:.0f} V). Confira o número de módulos em série.")

# --- indicadores
k = st.columns(5)
k[0].metric("Energia anual", f"{res['energia_anual_kwh']:,.0f} kWh".replace(",", "."))
k[1].metric("Yield específico", f"{res['yield_especifico_kwh_kwp']:,.0f} kWh/kWp".replace(",", "."))
k[2].metric("Performance Ratio", f"{res['performance_ratio']:.3f}")
k[3].metric("Potência CC", f"{res['potencia_cc_kwp']:.2f} kWp")
k[4].metric("FDI", f"{res['fdi']:.2f}")

k2 = st.columns(5)
k2[0].metric("GHI anual", f"{res['ghi_anual_kwh_m2']:.0f} kWh/m²")
k2[1].metric("POA anual", f"{res['poa_anual_kwh_m2']:.0f} kWh/m²",
             f"{res['ganho_transposicao_pct']:+.1f}%")
k2[2].metric("Média mensal", f"{res['geracao_media_mensal_kwh']:,.0f} kWh".replace(",", "."))
k2[3].metric("T célula em operação", f"{res['temp_celula_media_op']:.1f} °C")
k2[4].metric("Clipping", f"{res['perda_clipping_pct']:.2f}%")

st.divider()

aba1, aba2, aba3, aba4 = st.tabs(
    ["Mensal", "Cascata de perdas", "Série horária", "Componentes"])

with aba1:
    mm = mt.mensal(r)
    st.bar_chart(mm["Energia (kWh)"], height=280)
    st.dataframe(mm, use_container_width=True)

with aba2:
    casc = mt.cascata_perdas(projeto, r)
    st.dataframe(casc, use_container_width=True, hide_index=True)
    st.caption(
        "A queda grande no MPP é a eficiência de conversão do módulo "
        "(~20 %), não perda do sistema. As linhas seguintes são as perdas "
        "que você controla."
    )

with aba3:
    d = st.date_input("Dia", value=r.index[180].date(),
                      min_value=r.index[0].date(), max_value=r.index[-1].date())
    dia = r.loc[str(d)]
    st.line_chart(dia[["p_cc", "p_ca"]], height=260)
    st.line_chart(dia[["poa_global", "poa_efetiva"]], height=200)
    st.line_chart(dia[["temp_cel", "temp_air"]], height=200)

with aba4:
    ca, cb = st.columns(2)
    with ca:
        st.subheader("Módulo")
        st.caption(f"Origem: **{modulo.origem}** · modelo `{modulo.modelo_dc}`")
        st.json({k: round(v, 6) if isinstance(v, float) else v
                 for k, v in modulo.params.items()})
        if modulo.origem == "datasheet":
            st.caption(
                "Parâmetros ajustados a partir da placa. Erro típico de "
                "1–2 % no anual contra um arquivo PAN medido, concentrado "
                "em baixa irradiância e ângulos altos."
            )
    with cb:
        st.subheader("Dados meteorológicos")
        st.json({k: v for k, v in diag.items() if k != "alertas"})

st.divider()
csv = r.to_csv().encode("utf-8")
st.download_button("Baixar série horária (CSV)", csv,
                   file_name="solarbr_horario.csv", mime="text/csv")
