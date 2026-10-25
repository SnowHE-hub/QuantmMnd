"""T-054 D2R2：render 的计算器在 ratio=True 时改写“X 倍”，默认（S5 / S6 / D2R）行为不变."""
import copy

from quantmind.line_a.harness import small_aids


def _claims(text, value, unit=""):
    return [
        {"local_id": "c1", "claim_type": "reported_fact", "value": 300.0, "unit": "元", "evidence": [], "text": "经营现金流 300 元"},
        {"local_id": "c2", "claim_type": "reported_fact", "value": 100.0, "unit": "元", "evidence": [], "text": "净利润 100 元"},
        {"local_id": "c3", "claim_type": "computed", "formula": "c1/c2", "inputs": ["c1", "c2"], "value": value, "unit": unit, "text": text},
    ]


def test_ratio_rewritten_when_enabled():
    cl = _claims("经营现金流净额约为归母净利润的 2.92 倍，净利润有现金支撑。", 2.92)
    info: dict = {}
    small_aids._calculate(cl, set(), info, ratio=True)
    assert cl[2]["value"] == 3.0 and "3.00倍" in cl[2]["text"] and "2.92" not in cl[2]["text"]
    assert info["calc_fixed"] == ["c3"] and cl[2]["unit"] == "倍"


def test_ratio_untouched_by_default():
    cl = _claims("经营现金流净额约为归母净利润的 2.92 倍。", 2.92)
    before = copy.deepcopy(cl)
    small_aids._calculate(cl, set(), {}, ratio=False)
    assert cl == before


def test_ratio_skipped_when_ambiguous():
    cl = _claims("比值从 1.5 倍升到 2.92 倍。", 2.92)          # 两个“倍”：不改，照常校验
    before = copy.deepcopy(cl)
    small_aids._calculate(cl, set(), {}, ratio=True)
    assert cl[2]["text"] == before[2]["text"]
    cl = _claims("约为 2.92 倍，增长 10%。", 2.92)            # 混有百分数：不推断为倍
    small_aids._calculate(cl, set(), {}, ratio=True)
    assert "2.92 倍" in cl[2]["text"]
