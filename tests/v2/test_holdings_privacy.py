"""V2 Beta 隐私：持仓、成本、股数不进任何外部模型调用路径.
静态检查（持仓 / 规则 / 接口模块不导入 LLM 层与网络库）+ 动态检查（拦截 LLM 客户端与 socket，跑完整的账本、估值、诊断、导入导出）."""
from __future__ import annotations

import ast
import re
import socket
import sys
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[2]
SCOPE = [*sorted((ROOT / "quantmind/v2/holdings").glob("*.py")), *sorted((ROOT / "quantmind/v2/exits").glob("*.py")),
         ROOT / "quantmind/v2/api/holdings.py"]
FORBIDDEN_PREFIX = ("quantmind.line_a.harness", "quantmind.line_a.brain", "quantmind.line_a.formal", "requests", "httpx", "urllib",
                    "http.client", "aiohttp", "openai", "anthropic", "socket", "websocket", "smtplib", "ftplib")


def _imports(path: Path) -> set[str]:
    out = set()
    for n in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(n, ast.Import):
            out |= {a.name for a in n.names}
        elif isinstance(n, ast.ImportFrom) and n.module:
            out.add(n.module)
            out |= {f"{n.module}.{a.name}" for a in n.names}
    return out


def test_scope_is_not_empty():
    assert len(SCOPE) > 15


@pytest.mark.parametrize("path", SCOPE, ids=lambda p: p.name)
def test_no_llm_or_network_imports(path):
    bad = [m for m in _imports(path) if m.startswith(FORBIDDEN_PREFIX)]
    assert not bad, f"{path.name} 导入了 {bad}"


LOG_CALL = re.compile(r"\.(debug|info|warning|warn|error|exception|critical|log)\(")


@pytest.mark.parametrize("path", SCOPE, ids=lambda p: p.name)
def test_no_logging_or_printing_of_holdings(path):
    src = path.read_text(encoding="utf-8")
    if path.name == "holdings.py" and path.parent.name == "api":
        # 只为给 uvicorn.access 装脱敏过滤器而导入 logging（见 test_access_log_redaction），本身不记录任何东西
        assert "logging.Filter" in src and "addFilter" in src
    else:
        assert "import logging" not in src
    assert not LOG_CALL.search(src), f"{path.name} 有日志调用"
    if path.name not in ("diagnose.py", "sanity.py", "expected.py"):   # 命令行入口（expected.py 的构建器只打印日期和样本数）
        assert "print(" not in src


def test_end_to_end_makes_no_network_and_no_llm_call(tmp_path, monkeypatch, make_ref):
    """账本 → 估值 → 导入导出 → 诊断的完整路径里，任何 socket 连接和 LLM 层调用都会让测试失败."""
    def boom(*a, **k):
        raise AssertionError("持仓路径发起了网络连接")
    monkeypatch.setattr(socket.socket, "connect", boom)
    monkeypatch.setattr(socket, "create_connection", boom)
    before = {m for m in sys.modules if m.startswith("quantmind.line_a.harness.llm")}

    from quantmind.v2.exits.config import load_config
    from quantmind.v2.exits.context import Deps
    from quantmind.v2.exits.diagnose import diagnose_account
    from quantmind.v2.holdings.prices import WidePrices
    from quantmind.v2.holdings.store import HoldingsStore

    ref = make_ref()
    s = HoldingsStore(tmp_path / "p.sqlite", refdata=ref)
    s.create_account("a", "均衡", capital=100000)
    s.add_lot("a", ticker="600000.SH", buy_date="2026-10-12", shares=1000, price=10.0, fees=5.0, rationale="独一无二的隐私标记")
    days = pd.bdate_range("2026-01-05", "2026-10-23")
    rows = [{"ts_code": "600000.SH", "trade_date": d, "open": 10.0, "high": 10.1, "low": 9.9, "close": 10.0, "pre_close": 10.0,
             "vol": 1000.0, "adj_factor": 1.0} for d in days]
    px = WidePrices.from_long(pd.DataFrame(rows))
    s.import_csv("a", "lots", s.export_csv("a", "lots"), dry_run=True)
    cfg = load_config()
    empty = pd.DataFrame(columns=["up_limit", "down_limit"])
    deps = Deps(ref=ref, cfg=cfg, prices_fn=lambda d: px, scores=None, regime=None, events=None,
                universe_fn=lambda d, sd: ([], "test"), st_fn=lambda d: (set(), "test"), limits_fn=lambda d, t: empty,
                risk_cards_fn=lambda d: None)                 # 全部注入：不读数据湖
    res = diagnose_account(s, "a", pd.Timestamp("2026-10-23"), deps=deps, cfg=cfg)
    assert res["holdings"][0]["ticker"] == "600000.SH"
    after = {m for m in sys.modules if m.startswith("quantmind.line_a.harness.llm")}
    assert after == before, "诊断路径加载了 LLM 层"


def test_modules_import_without_loading_llm_layer():
    """在干净的子进程里导入全部持仓 / 规则 / 接口模块，确认 quantmind.line_a.harness（含 llm）没有被间接加载."""
    import subprocess
    mods = [f"quantmind.v2.holdings.{p.stem}" for p in sorted((ROOT / "quantmind/v2/holdings").glob("*.py"))]
    mods += [f"quantmind.v2.exits.{p.stem}" for p in sorted((ROOT / "quantmind/v2/exits").glob("*.py"))]
    mods = [m.removesuffix(".__init__") for m in mods] + ["quantmind.v2.api.holdings"]
    code = ("import sys, importlib\n"
            f"for m in {mods!r}: importlib.import_module(m)\n"
            "bad = sorted(m for m in sys.modules if m.startswith(('quantmind.line_a.harness', 'openai', 'anthropic')))\n"
            "print('BAD', bad)\nsys.exit(1 if bad else 0)\n")
    r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=120,
                       env={"PYTHONPATH": str(ROOT), "PATH": "/usr/bin:/bin"})
    assert r.returncode == 0, r.stdout + r.stderr
