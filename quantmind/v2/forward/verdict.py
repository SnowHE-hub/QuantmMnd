"""ENS 前瞻判定规则（预登记 docs/v2/prereg/M1_ens_forward_verdict.md 第 7 节的代码形式）.

纯函数，不读行情、不读常数文件以外的任何东西。常数全部在 docs/v2/prereg/M1_constants.json，
该文件的 sha256 写在预登记里；改常数等于改预登记，要另开登记。
"""
from __future__ import annotations

import json
import math
from pathlib import Path

CONSTANTS = Path(__file__).resolve().parents[3] / "docs/v2/prereg/M1_constants.json"
TIERS = ("继续", "降级", "下线", "证据不足")
#: 工作特性模拟用的真值水平（相对研究期 IC 的倍数）。只用于描述规则，不进入判定。
OC_LEVELS = {"研究期水平": 1.0, "四分之三": 0.75, "一半": 0.5, "四分之一": 0.25, "零": 0.0, "负一半": -0.5}


def load_constants(path: Path = CONSTANTS) -> dict:
    """读常数；对象常数里补上全局的 z_downgrade，判定函数只需要拿到对象这一层。"""
    con = json.loads(Path(path).read_text(encoding="utf-8"))
    con["objects"] = {n: {**c, "z_downgrade": con["z_downgrade"]} for n, c in con["objects"].items()}
    return con


def standard_error(s: float, k: int, sigma: float) -> float:
    """段均值之均值的标准误。段标准差取“本次估计”和“研究期”的较大者：
    K 很小时样本标准差本身不可靠，只用它会让运气好的小样本过度自信。"""
    return max(s if math.isfinite(s) else 0.0, sigma) / math.sqrt(k)


def classify_look(m: float, s: float, k: int, c: dict) -> str:
    """单个看点上的 IC 档位（净超额否决在 apply_veto 里另算）.

    m：前 K 段的段均值之均值；s：段均值的样本标准差；c：该对象的常数。
    顺序：下线 → 继续 → 降级 → 证据不足。四档互斥。
    """
    se = standard_error(s, k, c["sigma_segment"])
    z = float(c["z_look"][str(k)])                       # O'Brien-Fleming 型边界，见预登记第 8 节
    if m + z * se < 0:                                   # 严格：连上界都小于 0
        return "下线"
    if m - z * se > 0 and m >= c["theta_BE"]:            # 严格：下界大于 0，且点估计不低于盈亏平衡 IC
        return "继续"
    if m + c["z_downgrade"] * se < c["theta_BE"]:        # 中等强度：有证据低于盈亏平衡 IC
        return "降级"
    return "证据不足"


def veto_line(k_nav: int, c: dict) -> float:
    """否决线 = K·μ − 1.96·σ·√K（μ、σ 是研究期逐调仓段净超额）。"""
    return k_nav * c["nav_mean_segment"] - 1.96 * c["nav_sd_segment"] * math.sqrt(k_nav)


def apply_veto(tier: str, cum_excess: float | None, k_nav: int, c: dict) -> tuple[str, bool]:
    """净超额只能否决、不能确认：累计净超额跌破否决线时，“继续”和“证据不足”降为“降级”。
    “下线”和“降级”的档位不变，但仍如实返回是否越线。"""
    if cum_excess is None or k_nav < 1 or cum_excess >= veto_line(k_nav, c):
        return tier, False
    return ("降级", True) if tier in ("继续", "证据不足") else (tier, True)


def d_t_conclusion(m_d: float, s_d: float, k: int, c: dict, *, ic_tier: str) -> str:
    """T-034 §D 的配对 d_t 结论。串行把关：只有 IC 判“继续”才读 d_t；期数不足时只写规定措辞。"""
    n_weeks = k * c["segment_weeks"]
    if n_weeks < c["d_min_weeks"]:
        return f"期数不足（{n_weeks} 个周频期 < {c['d_min_weeks']}），不下结论"
    if ic_tier != "继续":
        return "IC 未判继续，d_t 只描述，不下结论"
    se = standard_error(s_d, k, c["sigma_segment_d"])
    z = float(c["z_look"][str(k)])
    return "前瞻检测到相对 Ridge 的增益" if m_d - z * se > 0 else "前瞻未检测到相对 Ridge 的增益"
