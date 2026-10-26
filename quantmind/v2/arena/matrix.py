"""quantmind.v2.arena.matrix — 登记的赛马组合矩阵与确认性比较（预登记：docs/work/tasks/V2-G2.md，改动要写进卡里）.

一次运行 = 窗口 × 风格 × 退出规则 × 资金档 × 持股数 N × 调仓周期 × 相位。四块（不是全因子，理由见 V2-G2 §3）：
- A 核心：5 种风格 × 8 种退出 × 4 档资金（各档主 N）× 每 4 周调仓 × 4 个相位 = 640；
- B 集中度：5 种风格 × {X0, X1} × 各档的其余 N（共 13 个）× 每 4 周 × 4 个相位 = 520；
- C 调仓周期：5 种风格 × {X0, X1} × 4 档（主 N）× 每 2 周 × 2 个相位 = 80；
- K 确认性：ENS × {X0, X1} × 4 档（主 N）× 每 4 周 × 4 个相位，窗口 LE = 32。
合计 1,272 次。A / B / C 用窗口 L，K 用窗口 LE（起点都由数据决定，见 engine.window_start）：
- L：矩阵里 5 种风格的打分源（ENS20、ENS63、RIDGE20）都有分数的第一个决策日 → 价格面板最后一天；
- LE：ENS20 有分数的第一个决策日 → 价格面板最后一天（ENS 用最长的历史做唯一的确认性比较）。
W6 / W3 是 T-052 的两个窗口，只用于等价性检验和冒烟测试，不进矩阵。
"""
from __future__ import annotations

from dataclasses import asdict, dataclass

from quantmind.v2.arena.exits import EXITS
from quantmind.v2.arena.styles import STYLES

ALL = frozenset({"MAIN", "CHINEXT", "STAR", "BSE"})
SMALL = frozenset({"MAIN", "CHINEXT"})
MAIN_ONLY = frozenset({"MAIN"})
BOARDS = {"all": ALL, "main+chinext": SMALL, "main_only": MAIN_ONLY}

TIERS: dict[int, dict] = {
    100_000: {"label": "10 万", "ns": (5, 10, 20, 30), "primary_n": 10, "boards": "main+chinext"},
    500_000: {"label": "50 万", "ns": (5, 10, 20, 30), "primary_n": 20, "boards": "main+chinext"},
    1_000_000: {"label": "100 万", "ns": (5, 10, 20, 30), "primary_n": 30, "boards": "all"},
    10_000_000: {"label": "1000 万", "ns": (5, 10, 20, 30, 100), "primary_n": 100, "boards": "all"},
}
PHASES = {4: 4, 2: 2}                   # 调仓周期（周度决策网格的步数）→ 相位个数（起点依次推后 0..k-1 个决策日）
CORE_STEP = 4
MATRIX_STYLES = ("ENS", "DEF", "BAL", "AGG", "CON")          # 固定下来：以后注册的新风格（如四维评分）不会自动进入本矩阵
MATRIX_EXITS = ("X0", "X1", "X2", "X3", "X4", "X5", "X6", "X7")
SIDE_EXITS = ("X0", "X1")
WINDOWS = {
    "L": "矩阵窗口：5 种风格的打分源（ENS20、ENS63、RIDGE20）都有分数的第一个决策日 → 价格面板最后一个交易日",
    "LE": "确认性窗口：ENS20 有分数的第一个决策日 → 价格面板最后一个交易日（只用于 K 块）",
    "W6": "T-052 的 6 个月窗口（等价性检验、冒烟测试；不进矩阵）",
    "W3": "T-052 的 3 个月窗口（等价性检验、冒烟测试；不进矩阵）",
}
SIM_FIXED = {"buffer_mult": 2.0, "exec_price": "open", "drift_band": 0.0, "lot_round": "floor",
             "fill_unaffordable": False}   # 与 T-052 主配置相同，矩阵里不变


@dataclass(frozen=True)
class ArenaConfig:
    window: str
    style: str
    exit: str
    aum: int
    n: int
    step: int
    phase: int
    boards: str

    @property
    def key(self) -> str:
        return f"{self.window}_{self.style}_{self.exit}_n{self.n}_s{self.step}_p{self.phase}_{self.aum}_{self.boards}"

    def to_json(self) -> dict:
        return asdict(self) | {"key": self.key}


def parse_key(key: str) -> ArenaConfig | None:
    """key → ArenaConfig；格式不对（或拼回去不等于原 key）返回 None。接口用它校验路径参数。"""
    parts = key.split("_", 7)                  # 前 7 段没有下划线；板块可能有（main_only）
    if len(parts) != 8:
        return None
    w, s, x, n, st, p, aum, boards = parts
    if not (n[:1] == "n" and st[:1] == "s" and p[:1] == "p" and n[1:].isdigit() and st[1:].isdigit()
            and p[1:].isdigit() and aum.isdigit()):
        return None
    c = ArenaConfig(w, s, x, int(aum), int(n[1:]), int(st[1:]), int(p[1:]), boards)
    if c.key != key or w not in WINDOWS or s not in STYLES or x not in EXITS or boards not in BOARDS:
        return None
    return c


def _cfgs_for(style, exit_, aum, n, step, window="L"):
    return [ArenaConfig(window, style, exit_, aum, n, step, p, TIERS[aum]["boards"]) for p in range(PHASES[step])]


def registered() -> list[dict]:
    """全部登记的组合（去重），每个带所属的块。顺序固定。"""
    out: dict[str, dict] = {}

    def add(block, cs):
        for c in cs:
            row = out.setdefault(c.key, c.to_json() | {"blocks": []})
            if block not in row["blocks"]:
                row["blocks"].append(block)
    for aum, t in TIERS.items():
        for s in MATRIX_STYLES:
            for x in MATRIX_EXITS:
                add("A", _cfgs_for(s, x, aum, t["primary_n"], CORE_STEP))
            for x in SIDE_EXITS:
                for n in t["ns"]:
                    if n != t["primary_n"]:
                        add("B", _cfgs_for(s, x, aum, n, CORE_STEP))
                add("C", _cfgs_for(s, x, aum, t["primary_n"], 2))
        for x in SIDE_EXITS:
            add("K", _cfgs_for("ENS", x, aum, t["primary_n"], CORE_STEP, window="LE"))
    return list(out.values())


def config_of(row: dict) -> ArenaConfig:
    return ArenaConfig(row["window"], row["style"], row["exit"], int(row["aum"]), int(row["n"]), int(row["step"]),
                       int(row["phase"]), row["boards"])


CONFIRMATORY = [
    {"id": f"C{j + 1}", "aum": aum, "tier": t["label"], "block": "K", "window": "LE", "style": "ENS",
     "n": t["primary_n"], "step": CORE_STEP, "phases": list(range(PHASES[CORE_STEP])), "boards": t["boards"],
     "treatment": "X1", "control": "X0",
     "statistic": "同相位配对的日净收益差（X1 − X0），4 个相位逐日平均（只用 4 个相位都在运行的日子）× 252 = 年化算术均值差；"
                  "两臂的决策日、选股池和前 1500 等权基准完全相同，所以它也等于净超额收益之差",
     # 登记后改动 5（外部统计审稿 2026-10-26，揭盲前）替换了原来"95% 下限 > 0"的判定；这里的文字与卡同步（2026-10-26 文字同步，判定不变）
     "interval": "对聚合日差 d_t 做移动块自助：块长 20 个交易日（10 / 40 / 60 日与 Politis–White 为敏感性），B = 50,000，种子 0；"
                 "中心化单侧 p；双侧 95% 与 98.75% 区间只作展示",
     "success": "单侧 H0: θ ≤ 0；4 档 Holm step-down 控制 FWER ≤ 5%，通过才写“检测到正向差异”；否则写“未检测到正向差异”"
                "（并写区间是否仍包含年化 ≥ 1pp 的正效应）；不做负向判定；失效或执行时点不成立 → “无法进行可靠确认性推断”"
                "（V2-G2 登记后改动 5 / 5.10）"}
    for j, (aum, t) in enumerate(TIERS.items())]


def summary() -> dict:
    rows = registered()
    blocks: dict[str, int] = {}
    for r in rows:
        for b in r["blocks"]:
            blocks[b] = blocks.get(b, 0) + 1
    return {"n_configs": len(rows), "blocks": blocks, "windows": WINDOWS,
            "tiers": {str(k): v | {"ns": list(v["ns"])} for k, v in TIERS.items()},
            "styles": [STYLES[s].to_json() for s in MATRIX_STYLES], "exits": [EXITS[x].to_json() for x in MATRIX_EXITS],
            "phases_by_step": {str(k): v for k, v in PHASES.items()}, "sim_fixed": SIM_FIXED,
            "confirmatory": CONFIRMATORY, "prereg": "docs/work/tasks/V2-G2.md"}
