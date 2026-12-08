import unittest
import pandas as pd
from solarbr.motor import mensal


class MensalTests(unittest.TestCase):
    def test_serie_parcial_comeca_no_mes_correto(self):
        r = pd.DataFrame({"ghi":[100.], "poa_global":[100.], "p_ca":[50.],
                          "temp_cel":[25.]}, index=pd.DatetimeIndex(["2026-07-01"]))
        self.assertEqual(mensal(r).index.tolist(), ["Jul"])
        self.assertAlmostEqual(mensal(r).iloc[0]["Energia (kWh)"], 0.0)

    def test_serie_multianual_distingue_anos(self):
        index = pd.date_range("2025-12-01", periods=14, freq="MS")
        r = pd.DataFrame({"ghi":100., "poa_global":100., "p_ca":1000.,
                          "temp_cel":25.}, index=index)
        m = mensal(r)
        self.assertEqual(len(m),14)
        self.assertEqual(m.index[0],"Dez/2025")
        self.assertEqual(m.index[-1],"Jan/2027")
        self.assertAlmostEqual(m["Energia (kWh)"].sum(),14.)


if __name__ == "__main__":
    unittest.main()
