"""外部模型预算测试用的配置：价格表、桶结构、上限、资源包读仓库的 configs/v2/llm_budget.yaml，两个 Claude 窗口换成测试常量.

为什么：窗口到期要人工续期（改 yaml）。测试注入的 today、固定时钟（conftest 的 llm_clock）、参数表里的日期都是按下面两个
窗口写的；直接用 yaml 里的窗口，续期一次就会让几十个和续期无关的测试失败。
故意钉住仓库 yaml 窗口的测试不走这里，各自标了"续期钉子"（grep 这四个字能全部找到）。
不叫 test_*.py，不会被 pytest 收集；和 test_arena_engine 一样按模块名导入（tests/ 下有两个 conftest.py，不从 conftest 导入）。
"""
from __future__ import annotations

from pathlib import Path

import yaml

LLM_BUDGET_YAML = Path(__file__).resolve().parents[2] / "configs/v2/llm_budget.yaml"
TEST_CLAUDE_WINDOW = {"start": "2026-10-31", "end": "2026-11-14"}        # 桶 claude
TEST_AGENT_WINDOW = {"start": "2026-11-01", "end": "2026-11-30"}         # 桶 claude_agent_eval


def pin_test_windows(cfg: dict) -> dict:
    """把 cfg 里两个 Claude 桶的窗口换成测试常量（就地改，并返回）。"""
    cfg["claude"]["window"] = dict(TEST_CLAUDE_WINDOW)
    cfg["claude_agent_eval"]["window"] = dict(TEST_AGENT_WINDOW)
    return cfg


def shipped_cfg() -> dict:
    """仓库 yaml 原样。只给"续期钉子"用。"""
    return yaml.safe_load(LLM_BUDGET_YAML.read_text(encoding="utf-8"))


def llm_test_cfg() -> dict:
    """仓库 yaml + 测试窗口。每次调用返回新的 dict。"""
    return pin_test_windows(shipped_cfg())
