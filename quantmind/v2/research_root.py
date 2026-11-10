"""quantmind.v2.research_root — 每日研究产物（research/daily/<日>/<文件>）在哪个根.

口径见 docs/v2/prereg/D1_decision_ledger.md 的“事后改动 17”。决策账本冻结、盘后复盘两处按下面的规则读两个根；
B4 的大脑事件（exits/events.py）也经过这里，但按 17.7 暂时只读主根（allow_claude=False）。

生产上有两个根（qm-t035 的 scripts/line_a/daily_shadow.sh）：
- 主根 data/line_a_v2：DeepSeek 连得上时，研究和大脑写这里，日报和网页读这里；
- Claude 根 data/line_a_v2_claude：DeepSeek 连不上且标记文件开着时，Claude 的临时研究和大脑写这里，不写主根。

规则（同样的文件永远得到同样的选择）：
1. 固定顺序：先主根，后 Claude 根。Claude 根只对 CLAUDE_FROM 及以后的日期算候选，更早的日期只看主根，与改动之前相同；
2. 取第一个“可用”的文件。可用与否由调用方给的 usable 判断，不给就是“文件存在”；
3. 都不可用时，取顺序上第一个存在的文件，让调用方照原来的写法报告它为什么不可用；都不存在返回 path = None；
4. 不看标记文件（它只说明现在开没开，不记录某一天当时的状态），不比较修改时间，不合并两份，不读任何外部配置。
只读，不写任何文件。
"""
from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

CLAUDE_FROM = "2026-11-11"          # 生效日（决策日 / 运行日，含当天）。改它之前先改预登记的“事后改动 17”
CLAUDE_SUFFIX = "_claude"           # Claude 根 = 主根同级目录、名字加这个后缀（与 qm-t035 claude_research.CLAUDE_SUBDIR 一致）
_ISO = re.compile(r"\d{4}-\d{2}-\d{2}")
_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.]*")


@dataclass(frozen=True)
class Pick:
    path: Path | None               # 选中的文件；两个根都没有这个文件时为 None
    root: Path | None               # 它所在的根
    is_primary: bool                # 在主根里（path 为 None 时也是 True）
    usable: bool                    # 通过了 usable 判断


def claude_root(primary: Path) -> Path:
    primary = Path(primary)
    return primary.with_name(primary.name + CLAUDE_SUFFIX)


def roots_for(d: str, primary: Path, claude: Path | None = None, *, allow_claude: bool = True) -> list[Path]:
    """d 这一天的候选根，按优先顺序。allow_claude=False：任何日期都只看主根。"""
    if not isinstance(d, str) or not _ISO.fullmatch(d):
        raise ValueError(f"日期要写成 YYYY-MM-DD：{d!r}")
    primary = Path(primary)
    if not allow_claude or d < CLAUDE_FROM:
        return [primary]
    return [primary, Path(claude) if claude is not None else claude_root(primary)]


def memo_usable(p: Path, d: str) -> bool:
    """大脑备忘可用：读得出，是 JSON 对象，as_of 等于这一天。DeepSeek 大脑没得出备忘时写的 {} 不算。"""
    try:
        m = json.loads(Path(p).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(m, dict) and m.get("as_of") == d


def pick(d: str, name: str, primary: Path, *, claude: Path | None = None, usable: Callable[[Path, str], bool] | None = None,
         allow_claude: bool = True) -> Pick:
    """research/daily/<d>/<name> 取哪个根里的那份。name 只能是单个文件名。allow_claude=False：只看主根。"""
    if not isinstance(name, str) or not _NAME.fullmatch(name):
        raise ValueError(f"文件名不合法：{name!r}")
    primary = Path(primary)
    have = []
    for r in roots_for(d, primary, claude, allow_claude=allow_claude):
        p = r / "research/daily" / d / name
        if not p.exists():
            continue
        if usable is None or usable(p, d):
            return Pick(p, r, r == primary, True)
        have.append((p, r))
    if have:
        p, r = have[0]
        return Pick(p, r, r == primary, False)
    return Pick(None, None, True, False)
