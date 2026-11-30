"""Testes de regressão. Rode depois de qualquer mexida no motor."""
import warnings
from solarbr import meteo, componentes as cp, motor as mt

ok = fail = 0
def check(nome, cond, det=""):
    global ok, fail
    if cond: ok += 1; print(f"  PASS  {nome}")
    else: fail += 1; print(f"  FALHA {nome}  {det}")

print("componentes")
mod = cp.ajustar_desoto("550W", 550, 41.8, 13.16, 49.7, 13.95, 72, 0.045, -0.275, -0.35, area=2.58)
check("ajuste 550W converge", mod.params["R_s"] > 0)
m450 = cp.ajustar_desoto("450W", 450, 34.5, 13.05, 41.3, 13.85, 60, 0.048, -0.28, -0.35, area=2.10)
check("ajuste 450W converge", m450.params["R_s"] > 0)
m330 = cp.ajustar_desoto("330W", 330, 37.6, 8.78, 45.9, 9.30, 72, 0.05, -0.30, -0.39, area=1.94)
check("ajuste 330W (célula inteira)", m330.params["R_s"] > 0)

try:
    cp.ajustar_desoto("ruim", 550, 41.8, 13.16, 49.7, 13.95, 144, 0.045, -0.275, -0.35)
    check("rejeita meia-célula errada", False, "deveria ter levantado erro")
except ValueError as e:
    check("rejeita meia-célula errada", "meia-célula" in str(e) or "convergiu" in str(e) or "Voc/célula" in str(e))
try:
    cp.ajustar_desoto("ruim2", 550, 55.0, 13.16, 49.7, 13.95, 72, 0.045, -0.275, -0.35)
    check("rejeita Vmp>Voc", False)
except ValueError:
    check("rejeita Vmp>Voc", True)
try:
    cp.ajustar_desoto("ruim3", 550, 41.8, 13.16, 49.7, 13.95, 72, 0.045, +0.275, -0.35)
    check("rejeita beta positivo", False)
except ValueError:
    check("rejeita beta positivo", True)

print("\nmeteo")
m = meteo.serie_sintetica(-23.55, -46.63, ghi_alvo=1750)
d = meteo.diagnosticar(m)
check("8760 linhas", d["linhas"] == 8760)
check("sem alertas", d["alertas"] == [])
check("GHI bate com alvo", abs(d["ghi_anual_kwh_m2"] - 1750) < 1)
mruim = m.copy(); mruim[["ghi","dhi"]] = mruim[["dhi","ghi"]].values
check("detecta colunas trocadas", any("trocadas" in a for a in meteo.diagnosticar(mruim)["alertas"]))

print("\nmotor")
inv = cp.Inversor(nome="5kW", p_ac_nom=5000, p_dc_max=7500, v_mppt_min=80,
                  v_mppt_max=550, eta_nom=0.975)
P = lambda **kw: mt.Projeto(local=mt.Local(latitude=-23.55, longitude=-46.63, altitude=760),
                            modulo=mod, inversor=inv, **kw)
p = P(arranjo=mt.Arranjo("telhado", 20, 0, 10, 1))
r = mt.simular(p, m); res = mt.resumo(p, r)
check("PR em faixa plausível", 0.70 < res["performance_ratio"] < 0.88, res["performance_ratio"])
check("yield em faixa plausível", 1100 < res["yield_especifico_kwh_kwp"] < 1800, res["yield_especifico_kwh_kwp"])
check("sem geração à noite", r.loc[r["poa_global"] <= 0, "p_ca"].sum() == 0)
check("p_ca <= p_cc", (r["p_ca"] <= r["p_cc"] + 1e-6).all())
check("nunca acima da nominal CA", r["p_ca"].max() <= 5000 * 1.001)
check("sem NaN", not r.isna().any().any())

# orientação: Norte deve ganhar de Sul no hemisfério sul
pn = P(arranjo=mt.Arranjo("telhado", 25, 0, 10, 1))
ps = P(arranjo=mt.Arranjo("telhado", 25, 180, 10, 1))
en = mt.resumo(pn, mt.simular(pn, m))["energia_anual_kwh"]
es = mt.resumo(ps, mt.simular(ps, m))["energia_anual_kwh"]
check("Norte > Sul (hem. sul)", en > es, f"N={en:.0f} S={es:.0f}")

# inclinação zero vs ótima
p0 = P(arranjo=mt.Arranjo("telhado", 0, 0, 10, 1))
e0 = mt.resumo(p0, mt.simular(p0, m))["energia_anual_kwh"]
check("inclinado > horizontal", en > e0, f"25gr={en:.0f} 0gr={e0:.0f}")

# clipping deve aparecer com FDI alto
inv_p = cp.Inversor(nome="3kW", p_ac_nom=3000, p_dc_max=4500, v_mppt_min=80,
                    v_mppt_max=550, eta_nom=0.975)
pc = mt.Projeto(local=mt.Local(latitude=-23.55, longitude=-46.63),
                arranjo=mt.Arranjo("telhado", 20, 0, 10, 1), modulo=mod, inversor=inv_p)
rc = mt.resumo(pc, mt.simular(pc, m))
check("FDI 1.83 gera clipping", rc["perda_clipping_pct"] > 1.0, rc["perda_clipping_pct"])

# solo: GCR alto deve perder
msul = meteo.serie_sintetica(-30.0, -51.2, ghi_alvo=1650)
Ps = lambda g: mt.Projeto(local=mt.Local(latitude=-30.0, longitude=-51.2),
    arranjo=mt.Arranjo("solo", 30, 0, 10, 1, gcr=g, altura=1.5, largura_mesa=2.3),
    modulo=mod, inversor=inv)
e_baixo = mt.resumo(Ps(0.25), mt.simular(Ps(0.25), msul))["energia_anual_kwh"]
e_alto = mt.resumo(Ps(0.80), mt.simular(Ps(0.80), msul))["energia_anual_kwh"]
check("GCR alto perde energia", e_alto < e_baixo * 0.97, f"{e_baixo:.0f} -> {e_alto:.0f}")

print(f"\n{ok} passaram, {fail} falharam")
raise SystemExit(1 if fail else 0)
