# -*- coding: utf-8 -*-
"""止盈三阶段：价位、阶段动作、一手约束。全离线。"""
import os
import sys
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from gates.take_profit import from_analysis, plan


def _bars(closes):
    return [{"d": "2026-01-%02d" % (i + 1), "o": c, "h": c, "l": c, "c": c, "v": 1}
            for i, c in enumerate(closes)]


class TakeProfitPlan(unittest.TestCase):
    def test_levels_from_one_r(self):
        out = plan(10.0, 9.0, bars=_bars([10.0] * 30), code="600000", market="CN", qty=1000)
        self.assertTrue(out["computable"])
        self.assertEqual(out["risk"], 1.0)
        self.assertEqual(out["levels"]["hold_until"], 11.5)
        self.assertEqual(out["levels"]["breakeven_stop"], 10.0)
        self.assertEqual(out["levels"]["trim_from"], 13.0)
        self.assertEqual(out["levels"]["trim_to"], 15.0)
        self.assertIn("目标1不是卖点", out["lines"][0])
        self.assertIn("不低于保本位", "".join(out["lines"]))

    def test_stage1_does_not_sell_at_one_r(self):
        out = plan(10.0, 9.0, close=11.0, bars=_bars([10.0] * 30),
                   code="600000", qty=1000, holding=True)
        self.assertEqual(out["stage"], "1")
        self.assertIn("不卖", out["action"])
        self.assertEqual(out["stop_now"], 9.0)

    def test_stage2_moves_stop_to_breakeven_without_selling(self):
        out = plan(10.0, 9.0, close=12.0, bars=_bars([10.0] * 30),
                   code="600000", qty=1000, holding=True)
        self.assertEqual(out["stage"], "2")
        self.assertIn("不卖", out["action"])
        self.assertEqual(out["stop_now"], 10.0)

    def test_stage3_trims_only_a_slice(self):
        closes = [10.0] * 25 + [13.2]
        out = plan(10.0, 9.0, close=13.2, bars=_bars(closes),
                   code="600000", qty=1000, holding=True, atr_pct=2.0)
        self.assertEqual(out["stage"], "3")
        self.assertEqual(out["trim_shares"], 100)
        self.assertIn("10%", out["action"])
        self.assertEqual(out["trail"], "21 EMA")

    def test_close_below_trail_exits_rest(self):
        closes = [20.0] * 25 + [13.2]
        out = plan(10.0, 9.0, close=13.2, bars=_bars(closes),
                   code="600000", qty=1000, holding=True, atr_pct=5.0)
        self.assertEqual(out["trail"], "9 EMA")
        self.assertIn("离场", out["action"])

    def test_star_board_does_not_trim_below_200(self):
        out = plan(10.0, 9.0, close=13.2, bars=_bars([10.0] * 30),
                   code="688001", qty=200, holding=True)
        self.assertEqual(out["trim_shares"], 0)
        self.assertIn("不减", out["trim_note"])

    def test_missing_stop_is_not_computable(self):
        out = plan(10.0, None)
        self.assertFalse(out["computable"])
        self.assertIn("列不出", out["line"])

    def test_from_analysis_uses_recommend_entry(self):
        analysis = {
            "meta": {"code": "600000", "market": "CN", "basis_close": 10.2},
            "odds_recommend": {"entry": 10.0, "stop": 9.0, "qty": 1000},
            "plan": {"buy_zone": {}},
            "struct": {"atr_pct": 2.0},
        }
        out = from_analysis(analysis, bars=_bars([10.0] * 30))
        self.assertEqual(out["levels"]["trim_from"], 13.0)
        self.assertFalse(out["holding"])
        self.assertIn("未确认持仓", out["action"])


if __name__ == "__main__":
    unittest.main()
