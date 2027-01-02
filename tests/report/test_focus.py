from gates import vcp_pullback
from gates.cup_handle import cup_handle
import report_render as rr


def test_vcp_current_bar_only():
    bars = [dict(d=str(i), o=99, c=100, l=98, h=110, v=100) for i in range(75)]
    for span in (5, 3, 1):
        bars.extend(dict(d=str(len(bars)), o=100, c=100, l=100-span, h=100+span, v=40)
                    for _ in range(5))
    bars.extend([dict(d="90", o=99, c=101, l=99, h=102, v=130),
                 dict(d="91", o=101, c=106, l=101, h=107, v=150),
                 dict(d="92", o=105, c=105, l=100, h=106, v=50)])
    assert not vcp_pullback.detect(bars[:-1])["hit"]
    assert vcp_pullback.detect(bars)["pivot_i"] == 90
    assert not vcp_pullback.detect(bars + [bars[-1]])["hit"]


def test_cup_handle_volume_and_depth():
    history = [dict(h=x, l=x-1, c=x, v=100) for x in
               [90]*10 + [100, 95, 90, 84, 81, 82, 85, 90, 96, 99]]
    handle = [dict(h=98, l=x, c=97, v=40) for x in (96, 94, 95)]
    breakout = dict(h=102, l=96, c=101, v=180)
    assert cup_handle(history + handle + [breakout])["breakout"]
    assert not cup_handle(history + handle + [dict(breakout, v=40)])
    assert not cup_handle(history + [dict(x,v=150) for x in handle] + [breakout])


def test_focus_keeps_veto_and_avoids_live_fetch(monkeypatch):
    from gates import tape_review
    monkeypatch.setattr(tape_review, "report_pack", lambda *a, **kw: 1/0)
    a = dict(meta=dict(code="301550", name="样本", basis_date="2026-12-29"),
             plan=dict(recommend=True, execution_block="暂停主推"),
             pullback_setup=dict(checks=dict(ema9=128.17, ema21=123.71)),
             odds_top=dict(entry=123.45), sector_risk=dict(risk="avoid",reason="退潮"))
    html = rr.render_focus(a, dict(exec_rows=[["买入", "123.45"]]))
    assert rr.check_html(html)[0]
    assert "暂停主推" in html and "退潮" in html and "128.17" in html
    assert "123.45" not in html and "全档赔率" not in html
