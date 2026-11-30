"""Regression: palette colours must not be corruptible by callers that adjust alpha."""
from zerofigure.themes.theme import qcolor


def test_qcolor_returns_independent_copies():
    a = qcolor("#6DE2A5")
    a.setAlphaF(0.0)
    b = qcolor("#6DE2A5")
    assert b.alphaF() == 1.0
    o = qcolor("rgba(6,7,9,0.62)")
    o.setAlphaF(o.alphaF() * 0.1)
    assert abs(qcolor("rgba(6,7,9,0.62)").alphaF() - 0.62) < 0.01
