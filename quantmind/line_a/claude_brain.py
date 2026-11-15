"""quantmind.line_a.claude_brain — DeepSeek 不通时用 Haiku 跑 Agent 大脑（到 2026-11-30 为止）.

大脑自 10-31 因 DeepSeek 被拦停摆。用户决定 T-057 纸面账户的资金和持仓可以发给 Anthropic，所以 `formal_plan` 在这条路径上放开。
**只放开纸面账户的字段，只在这条路径。** 研究路径的隐私检查不变。个人持仓库和真实账户规模绝不外发：
- 大脑的代码不读个人持仓库；
- `assert_paper_formal` 在发送之前核对：资金档和 aum 必须同时等于 `PAPER_TIERS` 和 `configs/line_a_v2/formal.yaml`。
  用户同意的是 T-057 这三档，不是 yaml 里的任何档，所以常量写死，改 yaml 放不开；
- `BrainTools.formal_plan` 只取白名单字段；请求体仍过 `assert_public` 和 `assert_public_body`，个人标记不放开。

为什么是单独的软步骤，不在 `formal --with-brain` 里跑：
- 大脑要读当天的研究，Claude 研究排在 ledger 之后，formal 那时还没有研究可读；
- 失败、挂起不能拖住 formal 和 ledger；
- 输出写 Claude 根，日报本来就读不到，放在 formal 里没有好处。

写哪里：`data/line_a_v2_claude/research/daily/<as_of>/brain_memo.json`、`brain_run.json`、`brain_status.json`，
`data/line_a_v2_claude/brain/flags_ledger.jsonl`。不写 DeepSeek 的 `data/line_a_v2/brain`。
标记单列为 T-056-H，不计入 T-056，见 qmv2 的 docs/v2/prereg/T-056_brain_haiku_model_change.md。

费用走 `claude_agent_eval` 桶，和研究共用账本与 0.50 美元日上限；研究在上限里给大脑留 `BRAIN_RESERVE_USD`。
余额不足 `BRAIN_MIN_USD` 就不开跑；途中到线或比值击穿时写 `brain_status.json`（state = budget）再退出。
退出码：0 完成或标记没开大脑；3 拒绝运行（0 次发送，或途中到线）；其他是异常。daily_shadow.sh 用 soft_step 调用。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import pandas as pd

from quantmind.common import nodump
from quantmind.line_a import claude_research as cr
from quantmind.line_a.atomic import atomic_write_json
from quantmind.line_a.harness.claude_llm import BUCKET, ClaudeBudget, ClaudeLLM, RunGate
from quantmind.line_a.harness.llm import BudgetExceededError

SERIES = "T-056-H"                       # 单列，不计入 T-056
PAPER_TIERS = {"aum_1e5": 100000, "aum_1e6": 1000000, "aum_1e7": 10000000}   # 用户同意发送的 T-057 纸面账户，写死
BRAIN_MIN_USD = cr.BRAIN_RESERVE_USD     # 当天剩余不足研究留出的份额就不开跑：跑不完的日子钱花了也没有标记（文档第 9 节）
DEADLINE_S = 900                         # 15 分钟后不再发请求
READ_UNTIL_S = 1080                      # 18 分钟时放弃在途请求；daily_shadow.sh 的 timeout 是 20 分钟
REQUEST_TIMEOUT_S = 600.0


def assert_paper_formal(rep: dict, paper_cfg: dict) -> None:
    """发送之前核对：这是 T-057 的纸面账户，不是别的。资金档和 aum 都必须同时等于 PAPER_TIERS 和 formal.yaml，多一档、改一个数都拒绝。"""
    tiers, want = rep.get("tiers"), paper_cfg.get("tiers")
    if not isinstance(tiers, dict) or not tiers or not isinstance(want, dict) or set(tiers) != set(want):
        raise cr.Refused("正式计划的资金档与 formal.yaml 不一致，不发送")
    if set(tiers) != set(PAPER_TIERS):
        raise cr.Refused("正式计划的资金档不是用户同意的 T-057 三档，不发送")
    for k, t in tiers.items():
        if t.get("aum") != want[k]["aum"]:
            raise cr.Refused(f"资金档 {k} 的 aum 与 formal.yaml 不一致，不发送")
        if t.get("aum") != PAPER_TIERS[k]:
            raise cr.Refused(f"资金档 {k} 的 aum 不是用户同意的 T-057 纸面账户，不发送")


def run(data_root: Path, as_of: str, *, marker: Path = cr.MARKER, budget_yaml: Path = cr.BUDGET_YAML, out_root: Path | None = None, cfg: dict | None = None,
        paper_cfg: dict | None = None, transport=None, key_fn=None, today=None, log=print) -> dict:
    """out_root、cfg、paper_cfg、transport、key_fn、today 只给测试和替身用，命令行不暴露。"""
    data_root = Path(data_root)
    input_root = data_root / cr.INPUT_SUBDIR
    out_root = Path(out_root) if out_root is not None else data_root / cr.CLAUDE_SUBDIR
    if out_root.resolve() == input_root.resolve():
        raise cr.Refused("Claude 的数据根不能是 data/line_a_v2")
    budget = ClaudeBudget(cfg if cfg is not None else cr.load_budget_cfg(budget_yaml), today=today)
    m = cr.read_marker(marker, budget.today())
    if not m["brain"]:
        log("标记文件没有开大脑（brain: true），不运行")
        return {"state": "off"}
    budget.window_check(cr.MODEL)
    iso, tag = str(pd.Timestamp(as_of).date()), cr.f6.ymd(as_of)
    day = out_root / "research/daily" / iso
    done = day / "brain_memo.json"
    if done.exists() and json.loads(done.read_text(encoding="utf-8")):
        log(f"{iso} 的大脑已经跑过，不重复")                    # 标记台账只追加，重跑会重复
        return {"state": "already_done"}
    rj = input_root / "formal" / iso / "report.json"
    if not rj.exists():
        raise cr.Refused(f"{iso} 没有正式计划")
    rep = json.loads(rj.read_text(encoding="utf-8"))
    if paper_cfg is None:
        from quantmind.line_a.formal import load_cfg
        paper_cfg = load_cfg()
    assert_paper_formal(rep, paper_cfg)
    cap = m["daily_cap_usd"]
    spent = budget.daily_spent(tag)
    if cap - spent < BRAIN_MIN_USD:
        raise cr.Refused(f"当天只剩 {cap - spent:.4f} 美元，不足 {BRAIN_MIN_USD}，不开跑")
    from quantmind.line_a import brain
    t0 = time.time()
    gate = RunGate(tag, cap, t0 + DEADLINE_S, t0 + READ_UNTIL_S)
    llm = ClaudeLLM(model=cr.MODEL, cache_dir=out_root / "research/_llm_cache", timeout_s=REQUEST_TIMEOUT_S, transport=transport, budget=budget, gate=gate,
                    effort=cr.EFFORT, cache_markers=True, key_fn=key_fn, log=log, allow_paper=True)
    log(f"Claude 大脑：{cr.MODEL}，effort {cr.EFFORT}，{iso}，序列 {SERIES}，当天已用 {spent:.4f} / {cap} 美元")

    def write_status(state: str, *, n_flags: int = 0, n_dropped: int = 0, n_tool_calls: int = 0, cap_stop: str | None = None) -> dict:
        use = budget.usage(tag)
        status = {"as_of": iso, "state": state, "provider": "claude", "model": cr.MODEL, "effort": cr.EFFORT, "prompt_cache": True, "bucket": BUCKET, "series": SERIES,
                  "ledger": str(budget.ledger_path(cr.MODEL)), "n_flags": n_flags, "n_dropped": n_dropped, "n_tool_calls": n_tool_calls, "usage_a0": use["by_role"].get("A0"),
                  "bytes_per_token": use["bytes_per_token"], "day_spent_usd": round(budget.daily_spent(tag), 6), "daily_cap_usd": cap, "cap_stop": cap_stop or gate.stop_reason,
                  "breach": gate.breach, "wall_s": round(time.time() - t0, 1), "temporary_until": m["expires"]}
        day.mkdir(parents=True, exist_ok=True)
        atomic_write_json(day / "brain_status.json", status)
        return status
    try:
        res = brain.run(data_root, out_root, iso, rep, llm=llm, input_root=input_root, flag_extra={"model": cr.MODEL, "effort": cr.EFFORT, "series": SERIES})
    except BudgetExceededError as e:                           # 到线或比值击穿：花掉的钱要看得到
        write_status("budget", cap_stop=str(e)[:200])
        raise
    status = write_status(res["status"], n_flags=len(res["memo"].get("flags", [])), n_dropped=len(res["dropped_flags"]), n_tool_calls=res["n_tool_calls"])
    log(f"完成：{res['status']}，{status['n_flags']} 个标记，剔除 {status['n_dropped']} 个，{res['n_tool_calls']} 次工具调用，当天累计 {status['day_spent_usd']:.4f} 美元")
    return status


def main(argv: list[str] | None = None) -> int:
    nodump.harden("claude_brain")  # 最先做：关掉内存转储；失败只警告，照常运行（docs/work/nodump_core_dumps.md）
    ap = argparse.ArgumentParser()
    ap.add_argument("--as-of", required=True)
    ap.add_argument("--data-root", type=Path, required=True)
    ap.add_argument("--marker", type=Path, default=cr.MARKER)
    a = ap.parse_args(argv)
    try:
        run(a.data_root, a.as_of, marker=a.marker)
    except (cr.Refused, BudgetExceededError) as e:
        print(f"拒绝运行：{e}", flush=True)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
