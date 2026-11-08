"""quantmind.line_a.claude_research — DeepSeek 不通时的临时影子研究（U23，到 2026-11-30 为止）.

用户选定：`claude-haiku-5-5`、effort high、提示缓存，全角色，每天不超过 5 案，美元日上限 0.50，只走 `claude_agent_eval` 桶。
由 scripts/line_a/daily_shadow.sh 在 DeepSeek 不通且标记文件存在时调用，是最后一个软步骤，在 ledger 之后运行。
启用、停用和切回见 docs/line_a/U23_claude_research.md。

**5 案怎么选**（设计理由）：
- 持仓 × 重大事件最多 2 只。这是 F6 规则里优先级最高的一类，也是这份研究对纸面组合最有用的一类，但这类每天有 10–15 只，
  不设限 5 个名额全被它占满，研究名单就基本等于纸面持仓的子集，排名和事件都看不到。
- 其余重大事件最多 1 只。F6 里事件先于排名，保留这个顺序，但只给 1 个名额。
- 剩下的（至少 2 只）给排名靠前：先是 20 日、63 日都靠前的，再 20 日、63 日交替，和 F6 一样；排名类跳过 10 个交易日内
  Claude 研究过的股票（这里的历史只用来轮换，不沿用结果），否则每天都是同样几只。
- 不留抽查样本。40 案时样本占 5%，5 案时要占 20%，而这份研究只有用户自己读，样本的价值撑不起这个份额。
- 名额不流动：持仓类不足 2 只时空出来的名额给排名，事件类不多占，这样持仓类占比的上限在代码里是确定的。
- 排名靠前的股票本身也可能是纸面持仓，所以日志和 status.json 写明名单里纸面持仓的只数和比例，占比 ≥ 80% 时写警告。

硬上限在 `make_selector` 里：不管 `f6.select` 选出多少，都截到 n 只，n 不超过 MAX_CASES。

**串行**：WORKERS = 1。日上限或截止时间触线时进行中的案例整案作废（`f6_research.run_research` 的 `one()`），并行时几个案例同时
作废，优先级靠前的也会丢（Judge U23 B1）。串行时只作废一案，排在后面的先丢。开新案例之前还看剩余额度（`admit`）。

**写哪里**：研究产物和请求缓存写 `<data_root>/data/line_a_v2_claude/`。账本不在这里，在 `llm_budget.yaml` 登记的
`data/line_a_v2/v2/llm_external_agent_eval/ledger/`，这是桶的目录，主控靠它看累计。A2 读公告全文时，PDF 缓存写
`data/lake/text/cninfo_pdf`（`tools_data.py`，与 DeepSeek 路径相同）。`data/line_a_v2/` 的其余部分只读（F4、旁路事件、纸面持仓）。
不跑大脑，不读 `latest_requests`，个人持仓库不读。

退出码：0 完成（可能 partial，看 status.json）；3 拒绝运行（标记、窗口、预算配置有问题，0 次发送）；其他是异常。
daily_shadow.sh 用 soft_step 调用，任何退出码都不影响当天生产。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from pathlib import Path

import pandas as pd

from quantmind.line_a import f6_research as f6
from quantmind.line_a.atomic import atomic_write_json
from quantmind.line_a.harness.claude_llm import BUCKET, ClaudeBudget, ClaudeLLM, RunGate, _valid_date
from quantmind.line_a.harness.llm import BudgetExceededError

MODEL = "claude-haiku-5-5"
EFFORT = "high"
MAX_CASES = 5
DAILY_CAP_USD = 0.50
F9_RESERVE_USD = 0.015                   # 案例阶段停在 上限 − 0.015，F9 要点还能写（5 案投影约 0.006 美元）
BRAIN_RESERVE_USD = 0.04                 # 标记开了大脑时给它留的份额：投影 ≤ 0.03，再加最后一步的占额；见 claude_brain.py
F9_MIN_MAX_TOKENS = 8000                 # F9 原来的 3,000 是按不思考定的；effort high 的思考也算在 max_tokens 里
HARD_END = "2026-11-30"                  # 桶窗口的终点；之后续用要用户决定并改 yaml
CAP_HOLDING_EVENT, CAP_EVENT = 2, 1
HOLDING_SHARE_WARN = 0.8
WORKERS = 1
CASE_EST_MIN_USD = 0.05                  # 还没有完成的案例可比时，开新案例至少要剩这么多
ADMIT_EST = max                          # 用当天已完成案例里最贵的一案估下一案，理由见文档第 4 节
# 串行 5 案的时间按 DeepSeek 历史步数和 U22 的延迟估算：中位 45 分钟，99% 在 51 分钟内（文档第 4 节）
MAX_WALL_S = 2700                        # 45 分钟后不开新案例（第 5 案 99% 在 42 分钟前开始）
CASE_DEADLINE_S = 3060                   # 51 分钟后案例阶段不再发请求
F9_DEADLINE_S = 3180                     # 53 分钟后不再发请求
READ_UNTIL_S = 3240                      # 54 分钟时在途请求也放弃，留时间写 status.json；daily_shadow.sh 的 timeout 是 55 分钟
REQUEST_TIMEOUT_S = 600.0                # 读超时；连接超时 20 秒。U22 的 Haiku 单步最长 108.6 秒
MARKER = Path("/home/lenovo/t030_scratch/research_claude.json")
BUDGET_YAML = Path("/home/lenovo/projects/qmv2-integration/configs/v2/llm_budget.yaml")
CLAUDE_SUBDIR = "data/line_a_v2_claude"
INPUT_SUBDIR = "data/line_a_v2"


class Refused(RuntimeError):
    """拒绝运行：一次都不发送。"""


def read_marker(path: Path, today: str) -> dict:
    """标记文件只能收紧，不能放宽：模型、effort、缓存固定；案数 ≤ 5，上限 ≤ 0.50，到期日 ≤ 11-30。其他情况一律拒绝。"""
    try:
        m = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise Refused(f"标记文件不存在：{path}") from None
    except (OSError, ValueError) as e:
        raise Refused(f"标记文件读不出来：{type(e).__name__}") from None
    if not isinstance(m, dict):
        raise Refused("标记文件不是 JSON 对象")
    if m.get("model") != MODEL or m.get("effort") != EFFORT or m.get("cache") is not True:
        raise Refused(f"标记文件的 model / effort / cache 必须是 {MODEL} / {EFFORT} / true")
    n, cap, exp = m.get("max_cases"), m.get("daily_cap_usd"), m.get("expires")
    if isinstance(n, bool) or not isinstance(n, int) or not 1 <= n <= MAX_CASES:
        raise Refused(f"标记文件的 max_cases 要在 1–{MAX_CASES} 之间")
    if isinstance(cap, bool) or not isinstance(cap, (int, float)) or not 0 < cap <= DAILY_CAP_USD:
        raise Refused(f"标记文件的 daily_cap_usd 要在 (0, {DAILY_CAP_USD}] 之间")
    if not isinstance(exp, str) or not _valid_date(exp) or exp > HARD_END:
        raise Refused(f"标记文件的 expires 要是不晚于 {HARD_END} 的 YYYY-MM-DD")
    if today > exp:
        raise Refused(f"标记文件已于 {exp} 到期（今天 {today}）")
    brain = m.get("brain", False)
    if not isinstance(brain, bool):
        raise Refused("标记文件的 brain 要是 true 或 false")
    return {"max_cases": n, "daily_cap_usd": float(cap), "expires": exp, "brain": brain}


def load_budget_cfg(path: Path = BUDGET_YAML) -> dict:
    import yaml
    try:
        cfg = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, yaml.YAMLError) as e:
        raise Refused(f"预算配置读不出来：{type(e).__name__}") from None
    if not isinstance(cfg, dict):
        raise Refused("预算配置不是对象")
    return cfg


def case_cfg(n: int) -> dict:
    return f6.CFG | {"max_cases": n, "n_sample": 0, "cap_holding_event": min(CAP_HOLDING_EVENT, n),
                     "cap_event": min(CAP_EVENT, max(0, n - CAP_HOLDING_EVENT)), "workers": WORKERS, "max_wall_s": MAX_WALL_S}


def make_selector(n: int, info: dict, log=print):
    """f6.run_research 的 select_fn。hist 是 Claude 自己的历史，只用于排名类的轮换；返回前清掉 fresh 和 last，所以全部角色都重跑，
    不沿用任何以前的结果（不进 10 日沿用）。大脑请求不用。"""
    def sel(as_of, f4, bypass, holdings, hist, days, cfg, brain_requests=()):  # noqa: ARG001
        got = f6.select(as_of, f4, bypass, holdings, hist, days, cfg, brain_requests=()).head(n).copy()
        got["fresh"], got["last"] = False, "{}"
        k = int(got["ticker"].isin(holdings).sum()) if len(got) else 0
        share = k / len(got) if len(got) else 0.0
        info.update({"n": len(got), "n_paper_holdings": k, "paper_holdings_share": round(share, 4),
                     "categories": dict(Counter(got["category"])) if len(got) else {}})
        log(f"研究名单 {len(got)} 只，其中纸面持仓 {k} 只（{share:.0%}），类别 {info['categories']}")
        if len(got) and share >= HOLDING_SHARE_WARN:
            log(f"警告：研究名单几乎全是纸面持仓（{share:.0%}）。请求里没有持仓标记，但发给模型的代码基本是纸面持仓的子集")
        return got
    return sel


def admit(runner, budget: ClaudeBudget, gate: RunGate, log=print):
    """开新案例之前看剩余额度：放不下估计的一案就不开，免得钱花在一个会被整案作废的案例上。估计偏低时日上限还在后面兜着。"""
    done: list[float] = []

    def run(llm, lake, as_of, ticker, roles, out_root, reuse=None):
        before = budget.daily_spent(gate.as_of)
        need = max(CASE_EST_MIN_USD, ADMIT_EST(done) if done else 0.0)
        if before + need > gate.cap_usd:
            why = f"剩余额度不够开新案例：已用 {before:.4f} + 估计 {need:.4f} > {gate.cap_usd} 美元"
            gate.stop(why)
            log(why)
            raise BudgetExceededError(why)
        case = runner(llm, lake, as_of, ticker, roles, out_root, reuse=reuse)
        done.append(budget.daily_spent(gate.as_of) - before)
        return case
    return run


def _inputs(data_root: Path, as_of: str) -> tuple:
    """只读 DeepSeek 数据根：当天日任务的 F4、旁路事件、证券名称，以及纸面持仓（T-057 的账本，不是个人持仓库）。"""
    from quantmind.line_a.pipeline import latest_holdings
    root = data_root / INPUT_SUBDIR
    runs = sorted((root / "runs" / as_of).glob("day_*.json"), key=lambda p: p.stat().st_mtime)
    if not runs:
        raise FileNotFoundError(f"no day run for {as_of}")
    o = json.loads(runs[-1].read_text(encoding="utf-8"))["outputs"]
    f4 = pd.read_parquet(o["f4"])
    bypass = pd.read_parquet(o["bypass"]) if "bypass" in o else pd.DataFrame(columns=["ticker", "importance", "n_events"])
    names = pd.read_parquet(o["f1"])["name"].to_dict() if "f1" in o else {}
    return f4, bypass, latest_holdings(root, as_of), names


def run(data_root: Path, as_of: str, *, marker: Path = MARKER, budget_yaml: Path = BUDGET_YAML, max_cases: int | None = None,
        out_root: Path | None = None, cfg: dict | None = None, inputs: tuple | None = None, transport=None, key_fn=None, case_runner=None,
        today=None, log=print) -> dict:
    """out_root、cfg、inputs、transport、key_fn、case_runner、today 只给测试和替身用，命令行不暴露。"""
    data_root = Path(data_root)
    out_root = Path(out_root) if out_root is not None else data_root / CLAUDE_SUBDIR
    if out_root.resolve() == (data_root / INPUT_SUBDIR).resolve():
        raise Refused("Claude 的数据根不能是 data/line_a_v2")
    budget = ClaudeBudget(cfg if cfg is not None else load_budget_cfg(budget_yaml), today=today)
    m = read_marker(marker, budget.today())
    n = min(max_cases or MAX_CASES, m["max_cases"], MAX_CASES)
    budget.window_check(MODEL)                                 # 窗口外在这里就拒绝，不读数据，不发送
    log(f"Claude 临时研究：{MODEL}，effort {EFFORT}，提示缓存，最多 {n} 案，日上限 {m['daily_cap_usd']} 美元，桶 {BUCKET}，到 {m['expires']}")
    f4, bypass, holdings, names = inputs if inputs is not None else _inputs(data_root, as_of)
    t0, tag = time.time(), f6.ymd(as_of)
    cap = m["daily_cap_usd"] - (BRAIN_RESERVE_USD if m["brain"] else 0.0)      # 大脑排在研究之后，先留出它的份额
    read_until = t0 + READ_UNTIL_S
    gate = RunGate(tag, max(0.0, cap - F9_RESERVE_USD), t0 + CASE_DEADLINE_S, read_until)
    cache = out_root / "research/_llm_cache"

    def make(g: RunGate, floor: int = 0) -> ClaudeLLM:
        return ClaudeLLM(model=MODEL, cache_dir=cache, timeout_s=REQUEST_TIMEOUT_S, transport=transport, budget=budget, gate=g,
                         effort=EFFORT, cache_markers=True, key_fn=key_fn, min_max_tokens=floor, log=log)
    info: dict = {}
    llm = make(gate)
    from quantmind.line_a.harness.slices import run_case
    res = f6.run_research(data_root, out_root, as_of, f4, bypass, holdings, cfg=case_cfg(n), llm_factory=lambda t: llm,
                          case_runner=admit(case_runner or run_case, budget, gate, log), log=log, select_fn=make_selector(n, info, log))
    day = Path(res["dir"])
    if gate.stop_reason:
        log(f"案例阶段停止：{gate.stop_reason}")

    def write_report(md: str) -> dict:
        use = budget.usage(tag)
        head = (f"> 由 {MODEL}（effort {EFFORT}，提示缓存）生成，不是 DeepSeek。DeepSeek 不通时的临时方案，到 {m['expires']} 为止。"
                f"本次 {use['total']['calls']} 次调用，{use['total']['cost_usd']:.4f} 美元（下面的人民币费用不适用）。"
                "日报和前端看不到这份研究。\n\n")
        (day / "f9_research.md").write_text(head + md, encoding="utf-8")
        return use
    write_report(f6.report(res, names, None))                  # 先写一份不用模型的，F9 阶段被超时杀掉也有报告
    f9_gate = RunGate(tag, cap, t0 + F9_DEADLINE_S, read_until)
    unusable = res["status"]["state"] == "unavailable" or gate.breach is not None   # 占额假设已经不成立：不再发任何请求
    use = write_report(f6.report(res, names, None if unusable else make(f9_gate, F9_MIN_MAX_TOKENS)))
    spent = budget.daily_spent(tag)
    atomic_write_json(day / "f9_summaries.json", res.get("summaries", []))
    res["cases"].assign(model=MODEL).to_parquet(day / "f6_cases.parquet")
    status = res["status"] | {
        "provider": "claude", "model": MODEL, "effort": EFFORT, "prompt_cache": True, "bucket": BUCKET,
        "ledger": str(budget.ledger_path(MODEL)), "daily_cap_usd": m["daily_cap_usd"], "brain_reserve_usd": BRAIN_RESERVE_USD if m["brain"] else 0.0, "day_spent_usd": round(spent, 6), "cap_stop": gate.stop_reason,
        "breach": gate.breach or f9_gate.breach, "workers": WORKERS, "list": info, "usage": use, "temporary_until": m["expires"], "wall_s": round(time.time() - t0, 1)}
    atomic_write_json(day / "status.json", status)
    log(f"完成：{status['n_ok']} / {status['n_selected']} 案，状态 {status['state']}，本次 {use['total']['cost_usd']:.4f} 美元，"
        f"当天累计 {spent:.4f} 美元，缓存读取占比 {use['total']['read_share']}")
    return status


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--as-of", required=True)
    ap.add_argument("--data-root", type=Path, required=True)
    ap.add_argument("--marker", type=Path, default=MARKER)
    ap.add_argument("--max-cases", type=int, help=f"只能收紧，硬上限 {MAX_CASES}")
    a = ap.parse_args(argv)
    if a.max_cases is not None and a.max_cases < 1:
        print("拒绝运行：--max-cases 要 ≥ 1", flush=True)
        return 3
    try:
        run(a.data_root, a.as_of, marker=a.marker, max_cases=a.max_cases)
    except (Refused, BudgetExceededError) as e:
        print(f"拒绝运行，0 次发送：{e}", flush=True)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
