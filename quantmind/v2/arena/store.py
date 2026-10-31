"""quantmind.v2.arena.store — 赛马结果的读写（只写 data/line_a_v2/v2/arena/，不覆盖已有结果）.

目录：<OUT>/<set>/<batch>/<key>/{summary.json, nav.parquet, trades.parquet, exits.parquet, rejects.parquet,
skipped.parquet, refills.parquet, daily.parquet}。set ∈ {matrix, smoke}；batch = 一次运行的批次号（开始时间），
同一个批次里同一个 key 已经存在（有 summary.json）就报错，不覆盖。
写入是原子的：先写到同批次下的临时目录 .tmp_<key>_<pid>，写完 summary.json 再改名成 <key>。旧版本中途被杀留下的
没有 summary.json 的 <key> 目录不算完成：改名成 <key>.incomplete-<时间> 保留（不删），再重写（Judge P3.1 S2）。
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

import pandas as pd

from quantmind.line_a.ledger import ROOT

OUT = ROOT / "data/line_a_v2/v2/arena"
SETS = ("matrix", "smoke", "robust", "baseline")
# robust：K 块的执行稳健性另跑（V2-G2 改动 5.8），key = <情形>__<登记 key>；
# baseline：U3 附录的朴素基线 REV5 另跑（不属于预登记，见 appendix.py），key 与矩阵同格式
KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_+\-]{0,159}$")      # 不允许 "." 与 "/"：不会跳出结果目录
BATCH_RE = re.compile(r"^\d{8}T\d{6}$")
TAG_CN = {"rebalance": None, "refill": "补位买入（退出后的空位，按最近一个决策日的风格排名）", "writeoff": None}


def new_batch() -> str:
    return time.strftime("%Y%m%dT%H%M%S")


def _dir(set_: str, batch: str, key: str | None = None) -> Path:
    if set_ not in SETS:
        raise ValueError(f"set must be one of {SETS}")
    if not BATCH_RE.match(batch):
        raise ValueError("bad batch id")
    d = OUT / set_ / batch
    if key is not None:
        if not KEY_RE.match(key):
            raise ValueError("bad key")
        d = d / key
    return d


def _reason(tag: str, old: str) -> str:
    if tag.startswith("exit:"):
        return "退出规则触发：" + tag[5:]
    return TAG_CN.get(tag) or old


def save(set_: str, batch: str, out: dict, metrics: dict, extra: dict | None = None) -> Path:
    key = out["config"]["key"]
    final = _dir(set_, batch, key)
    if (final / "summary.json").exists():
        raise FileExistsError(f"{final} exists; results are never overwritten")
    if final.exists():                                        # 半写的目录：保留改名，不删
        final.rename(final.parent / f"{key}.incomplete-{time.strftime('%Y%m%dT%H%M%S')}-{os.getpid()}")
    d = final.parent / f".tmp_{key}_{os.getpid()}"
    d.mkdir(parents=True)
    r, sim = out["result"], out["sim"]
    nav = r["nav"].copy()
    nav["drawdown"] = nav["equity"] / nav["equity"].cummax() - 1
    nav.to_parquet(d / "nav.parquet")
    led = out.get("ledger")
    if led is not None:
        tr = led["trades"].copy()
        if len(tr) and "tag" in tr:
            tr["reason"] = [_reason(t, o) for t, o in zip(tr["tag"], tr["reason"], strict=True)]
        tr.to_parquet(d / "trades.parquet")
        led["daily"].to_parquet(d / "daily.parquet")
    for k in ("exits", "rejects", "skipped", "refills"):
        v = r.get(k)
        if v is not None and len(v):
            v.to_parquet(d / f"{k}.parquet")
    summ = {"config": out["config"], "style": sim.style.to_json(), "exit_policy": sim.policy.to_json(),
            "sim_config": {k: (sorted(v) if isinstance(v, frozenset) else v) for k, v in vars(sim.cfg).items()
                           if k not in ("tiers", "weight_fn")},
            "window": {"start": str(sim.start.date()), "end": str(sim.end.date()),
                       "first_decision": str(sim.rebal[0].date()), "n_decisions": len(sim.targets),
                       "n_skipped_decisions": len(sim.skipped)},
            "metrics": metrics, "checks": out.get("checks"), "secs_sim": out.get("secs_sim"),
            "secs_audit": out.get("secs_audit"), "pending_orders_at_end": len(sim.pending)} | (extra or {})
    (d / "summary.json").write_text(json.dumps(summ, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    d.rename(final)                                           # 同一文件系统里的改名是原子的（上面已确认 final 不存在）
    return final


# ------------------------------------------------------------------ 读（接口用）
def batches(set_: str) -> list[str]:
    base = OUT / set_
    if set_ not in SETS or not base.exists():
        return []
    return sorted(p.name for p in base.iterdir() if p.is_dir() and BATCH_RE.match(p.name))


def resolve_batch(set_: str, batch: str) -> str | None:
    bs = batches(set_)
    if batch == "latest":
        return bs[-1] if bs else None
    return batch if batch in bs else None


def list_runs(set_: str, batch: str) -> list[dict]:
    b = resolve_batch(set_, batch)
    if b is None:
        return []
    rows = []
    for f in sorted(_dir(set_, b).glob("*/summary.json")):
        s = json.loads(f.read_text(encoding="utf-8"))
        rows.append({"key": s["config"]["key"], "batch": b, "config": s["config"], "metrics": s.get("metrics"),
                     "checks_passed": (s.get("checks") or {}).get("passed")})
    return rows


def read_run(set_: str, batch: str, key: str) -> dict | None:
    b = resolve_batch(set_, batch)
    if b is None:
        return None
    d = _dir(set_, b, key)
    if not (d / "summary.json").exists():
        return None
    rd = lambda n: pd.read_parquet(d / f"{n}.parquet") if (d / f"{n}.parquet").exists() else pd.DataFrame()  # noqa: E731
    return {"batch": b, "summary": json.loads((d / "summary.json").read_text(encoding="utf-8")),
            "nav": rd("nav"), "trades": rd("trades"), "exits": rd("exits"), "rejects": rd("rejects"),
            "skipped": rd("skipped")}
