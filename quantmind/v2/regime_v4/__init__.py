"""quantmind.v2.regime_v4 — 态势 regime-v4 影子版（U4，预登记 docs/v2/prereg/U4_regime_v4.md）.

与 regime-v3 并行、只作影子：不改 quantmind/v2/regime.py 与 configs/v2/regime.yaml，不进任何线上计划。
- ext_data：公开数据拉取（repo_daily / shibor / index_daily 000985.CSI / index_global / fx_daily / new_share），只写 market_ext/ 新文件；
- features：资金面、主参照中证全指、广度与集中度、断点打标；
- classify：6 态规则与滞后（两个抢占态）；
- overlay：D' 盘前叠加层（外盘、汇率、一级市场；确认前"待验证"）；
- placebo：块置换 / 随机切换日安慰剂、块自助检验、门槛；
- build：历史回填与每日增量（只写新文件，已有日期逐位不变）。
"""
from __future__ import annotations

from pathlib import Path

import yaml

PKG = Path(__file__).resolve().parent
CFG_PATH = PKG / "config.yaml"
POLICY_PATH = PKG / "policy_rate.yaml"
BREAKS_PATH = PKG / "breaks.yaml"


def load_cfg(path: Path = CFG_PATH) -> dict:
    return yaml.safe_load(Path(path).read_text(encoding="utf-8"))


def load_yaml(path: Path) -> dict:
    return yaml.safe_load(Path(path).read_text(encoding="utf-8"))
