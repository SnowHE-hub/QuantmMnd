#!/usr/bin/env python3
"""T-055 全系统数据清单 / inventory for the personal display front-end.

Read-only walk of:
  - /home/lenovo/projects/quantmind/data          (~64 GB)
  - /home/lenovo/qm_fwd_root                      (~11 GB, forward shadow root)
  - /home/lenovo/projects/qm-t035/{quantmind,scripts,configs,docs/work/tasks}
    (directory structure + task titles only)

Outputs (only writes under data/line_a_v2/dsh_out/t55/):
  - data_catalog.json   machine readable catalog
  - data_catalog.md     human readable report

Design notes:
  * parquet schema comes from footer metadata; date column min/max is read
    column-by-column in batches, never the full table.
  * one representative (latest) file per normalized file-name pattern is
    sampled; `must` patterns make sure the important tables are represented.
  * `_llm_cache`, `.env*`, `*secret*`, `*credential*`, account_profiles.yaml
    are never parsed.  Their bytes are still counted in directory totals.
  * no dependency on the quantmind package; only pandas/pyarrow/numpy.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sqlite3
import sys
import time
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

DATA_ROOT = Path("/home/lenovo/projects/quantmind/data")
FWD_ROOT = Path("/home/lenovo/qm_fwd_root")
OUT_DIR = DATA_ROOT / "line_a_v2" / "dsh_out" / "t55"
REPO_T035 = Path("/home/lenovo/projects/qm-t035")
TASK_DOCS = REPO_T035 / "docs" / "work" / "tasks"

SKIP_DIR_NAMES = {"_llm_cache", "_ds_cache", "_gold_llm_cache", "__pycache__", ".git",
                  ".ipynb_checkpoints", ".pytest_cache", ".mypy_cache"}
SKIP_NAME_PARTS = ("secret", "credential", ".env", "account_profiles")
DATE_COLS = ["trade_date", "as_of", "date", "report_date", "publish_date", "ann_date",
             "end_date", "cal_date", "list_date", "last_bar", "day", "month"]
PRIMARY_DATE_COLS = {"trade_date", "as_of", "date", "report_date", "publish_date"}

# ----------------------------------------------------------------------------
# file name patterns
# ----------------------------------------------------------------------------
_RE_HASH = re.compile(r"(?<![0-9a-f])[0-9a-f]{12}(?![0-9a-f])")
_RE_DATE = re.compile(r"\b20\d{2}-\d{2}-\d{2}\b")
_RE_DATE8 = re.compile(r"\b20\d{6}\b")
_RE_MONTH = re.compile(r"\b20\d{2}-\d{2}\b")
_RE_YEAR = re.compile(r"(?<![\d-])20\d{2}(?![\d-])")
_RE_FOLD = re.compile(r"fold_\d+")
_RE_BATCH = re.compile(r"batch_\d+")
_RE_ROUND = re.compile(r"round_\d+")


def norm_name(name: str) -> str:
    s = _RE_HASH.sub("<hash>", name)
    s = _RE_DATE.sub("<date>", s)
    s = _RE_DATE8.sub("<date8>", s)
    s = _RE_MONTH.sub("<month>", s)
    s = _RE_YEAR.sub("<yyyy>", s)
    s = _RE_FOLD.sub("fold_<k>", s)
    s = _RE_BATCH.sub("batch_<k>", s)
    s = _RE_ROUND.sub("round_<k>", s)
    # books: strategy name before the first "__"
    s = re.sub(r"^[a-z0-9_]+?__", "<strategy>__", s)
    return s


# ----------------------------------------------------------------------------
# walk
# ----------------------------------------------------------------------------
def scan_root(root: Path, key: str) -> tuple[list[dict], dict]:
    """Walk one root; return file records (incl. skipped flags) + skip stats."""
    files: list[dict] = []
    skipped_dirs: Counter = Counter()
    skipped_bytes: Counter = Counter()
    skipped_n = 0
    started = time.time()
    stack = [(root, "")]
    while stack:
        d, rel_dir = stack.pop()
        try:
            with os.scandir(d) as it:
                entries = list(it)
        except OSError as exc:
            print(f"[warn] cannot list {d}: {exc}", file=sys.stderr)
            continue
        for e in entries:
            rel = f"{rel_dir}/{e.name}" if rel_dir else e.name
            try:
                if e.is_dir(follow_symlinks=False):
                    if e.name in SKIP_DIR_NAMES or e.name.startswith("_llm_cache"):
                        skipped_dirs[e.name] += 1
                        # size only (never parse cache contents)
                        for sub, _, names in os.walk(e.path):
                            for n in names:
                                try:
                                    st = os.stat(os.path.join(sub, n), follow_symlinks=False)
                                    skipped_bytes[e.name] += st.st_size
                                    skipped_n += 1
                                except OSError:
                                    pass
                        continue
                    stack.append((e.path, rel))
                elif e.is_file(follow_symlinks=False):
                    low = e.name.lower()
                    skip = any(p in low for p in SKIP_NAME_PARTS) or e.name in SKIP_DIR_NAMES
                    st = e.stat(follow_symlinks=False)
                    files.append({
                        "root": key, "rel": rel, "abs": e.path,
                        "name": e.name, "size": st.st_size, "mtime": st.st_mtime,
                        "skip": skip,
                    })
            except OSError:
                continue
    stats = {
        "root": str(root), "files": len(files) + skipped_n,
        "parsed_files": len(files),
        "bytes": sum(f["size"] for f in files) + sum(skipped_bytes.values()),
        "parsed_bytes": sum(f["size"] for f in files),
        "skipped_dirs": dict(skipped_dirs), "skipped_bytes": dict(skipped_bytes),
        "skipped_files": skipped_n,
        "walk_seconds": round(time.time() - started, 1),
    }
    return files, stats


# ----------------------------------------------------------------------------
# curated groups
# ----------------------------------------------------------------------------
# includes : (root_key, prefix, max_depth)  max_depth = 0 means files directly
#            inside the prefix; None means the whole subtree.
# excludes : (root_key, prefix) prefix match on rel path
GROUPS = [
    # ---------------- 市场数据 ----------------
    dict(
        id="market_lake_core", category="市场数据", title="Tushare 日频数据湖（核心表）",
        includes=[("data", "lake", 0), ("data", "lake/bse", None)],
        excludes=[("data", "lake/text"), ("data", "lake/events"), ("data", "lake/events_purchased"),
                  ("data", "lake/events_relay"), ("data", "lake/_backup"), ("data", "lake/_quarantine"),
                  ("data", "lake/_checkpoints")],
        display_paths=["data:lake/*.parquet", "data:lake/bse"],
        must=["daily.parquet", "daily_basic.parquet", "stock_basic.parquet", "margin.parquet",
              "north_bound.parquet", "income.parquet", "index_daily.parquet"],
        purpose="A 股日频行情、估值、财务、两融、北向持股的连续数据湖；以 trade_date 为键做严格 PIT 窗口读取，是回测/面板的底层来源。",
        producer="scripts/build_data_lake.py、scripts/daily_update.py、scripts/backfill_tushare.py → quantmind/data/lake.py::write_lake（幂等 merge）",
        consumers="quantmind/data/lake.py::read_lake_window；quantmind/features/weekly_panel.py；quantmind/line_a/{snapshot,f6_research}.py、harness/tools_data.py",
        confidence="confirmed", regenerable="否（可通过 Tushare 重下，但历史逐日回补成本高）",
        notes="lake/_backup_* 是每日副本、_checkpoints 是写入检查点，单独归类。",
    ),
    dict(
        id="market_lake_backups", category="市场数据", title="数据湖每日备份 / 隔离副本",
        includes=[],
        excludes=[],
        display_paths=["data:lake/_backup_*", "data:lake/_quarantine_*"],
        must=[],
        purpose="lake 下每日 _backup_YYYYMMDD 与 _quarantine_* 快照副本，用于回滚和事故隔离。",
        producer="scripts/data_pipeline/update_lake_latest.py、update_fundamentals_latest.py（首次写入前复制到 _backup_<YYYYMMDD>）",
        consumers="人工恢复/审计（正常读写路径不读）",
        confidence="inferred", regenerable="是（源表仍在 lake 时可重建）",
        notes="只在文件名层归类，不做 schema 抽样。",
        match_override=r"(^|/)(lake)/(_backup|_quarantine)",
    ),
    dict(
        id="market_lake_pit", category="市场数据", title="财务数据时点（PIT）审计集",
        includes=[("data", "lake_pit", None)], excludes=[], must=["fina_indicator"],
        purpose="按公告日/报告期保存的历史财务版本，用于 T-039 的 PIT 审计（同一报告期的多版本）。",
        producer="scripts/data_pipeline/fetch_fin_versions.py（--out data/lake_pit）",
        consumers="scripts/audit_*、research/pit_audit；研究性检查",
        confidence="confirmed", regenerable="否（重新拉取 Tushare 可近似重建）",
        notes="",
    ),
    dict(
        id="market_raw_prices", category="市场数据", title="原始行情面板与批量快照",
        includes=[("data", "raw", None)], excludes=[], must=["alpha_prices_panel.parquet", "daily_prices_panel"],
        purpose="从 Tushare 拉取后拼接的原始价格面板（含复权价/复权因子）、bulk_v1 批量快照和每日数据校验报告。",
        producer="scripts/build_daily_price_panel.py、scripts/download_data.py、scripts/validate_daily_price_panel.py",
        consumers="quantmind/data/handler.py、quantmind/features/*、line_a 评分与账本",
        confidence="confirmed", regenerable="部分（可从 lake 重建，但 bulk_v1 是供应商原始抓取）",
        notes="文件名带 2026100x 后缀的是按日快照。",
    ),
    dict(
        id="market_panel", category="市场数据", title="训练/验证因子面板（周频 v1–v6.1）",
        includes=[("data", "panel", None)], excludes=[], must=["alpha_panel_v4.parquet", "train.parquet", "test.parquet"],
        purpose="按季度/周频时点切片的宽表因子面板（估值、质量、动量、北向、两融等），以及 train/val/test 切分与 v6.1 扩展因子。",
        producer="scripts/build_full_panel.py、scripts/build_panel.py、scripts/build_monthly_features.py、scripts/build_train_test_split.py",
        consumers="scripts/train_*.py、scripts/champion_challenger.py、quantmind/features/weekly_panel.py、backtest/*",
        confidence="confirmed", regenerable="是（由 lake/raw 重算）",
        notes="同一目录有多个版本（v1..v6_1），旧版仅为可复现保留。",
    ),
    dict(
        id="market_prices", category="市场数据", title="指数/基准日线",
        includes=[("data", "prices", None)], excludes=[], must=["csi300"],
        purpose="沪深 300 及指数日线 OHLCV/复权收盘，用作基准与市场状态输入。",
        producer="scripts/build_daily_price_panel.py / download_data.py",
        consumers="quantmind/line_a/m_market.py、f8_books.py、backtest 基准",
        confidence="confirmed", regenerable="是（Tushare 重下）", notes="",
    ),
    dict(
        id="market_qlib_v6", category="市场数据", title="Qlib 格式导出（v6 / v6.1）",
        includes=[("data", "qlib_cn_daily_v6", None), ("data", "qlib_cn_daily_v6_1", None)],
        excludes=[], must=["calendars/day.txt", ".bin"],
        purpose="给 Qlib/深度学习流程用的 per-ticker 二进制特征与日历，由 v6/v6.1 面板导出。",
        producer="scripts/survivorship/p4a_dump_v6.py（复用 scripts/bakeoff/p1_dump_bin.py）；v6.1 重指向后重新 dump",
        consumers="scripts/bakeoff/*、scripts/survivorship/p4b_alpha158_v6.py（qlib.init provider_uri 指向该目录）",
        confidence="confirmed", regenerable="是（由 panel 重新 dump）", notes="",
    ),
    dict(
        id="market_qlib_base", category="市场数据", title="Qlib 格式导出（基础版）",
        includes=[("data", "qlib_cn_daily", None)], excludes=[], must=["calendars/day.txt", ".bin"],
        purpose="较早的 Qlib 日频导出，特征版本早于 v6。",
        producer="scripts/bakeoff/p1_dump_bin.py（alpha_prices_panel → qlib bin + G1 自检）",
        consumers="scripts/bakeoff/p3a_alpha158_asof.py、p3c_sequence.py（qlib.init provider_uri 指向该目录）",
        confidence="confirmed", regenerable="是", notes="",
    ),
    dict(
        id="market_qlib_fwd", category="市场数据", title="前瞻/隔离用 Qlib 导出",
        includes=[("data", "qlib_cn_daily_fwd_20261020", None), ("data", "qlib_cn_daily_fwd_20261021", None),
                  ("data", "qlib_cn_daily_fwd_20261022", None), ("data", "qlib_cn_daily_fwd_20261023", None),
                  ("data", "_quarantine_20261022_qlib_fwd_g1_selection", None)],
        excludes=[], must=["calendars/day.txt", ".bin"],
        purpose="T-030 前瞻滚动时为 2026-10-20..23 各日单独 dump 的 Qlib 数据；quarantine 是 G1 选择口径出错后被隔离的一份。",
        producer="T-030/T-036 前瞻滚动时重跑 p1_dump_bin / p4a_dump_v6（推断；目录名带 20261020..23）",
        consumers="前瞻模型训练/诊断（一次性）", confidence="inferred",
        regenerable="是（由当日面板重 dump）", notes="隔离目录保留是为了审计，不建议删除。",
    ),
    dict(
        id="market_gpu_panel", category="市场数据", title="GPU 模型日频面板（T-030）",
        includes=[("data", "gpu_v1/panel", None), ("data", "gpu_v1/seq", None)],
        excludes=[], must=["a158", "base", "sh", "fnd", "sector", "market", "event"],
        purpose="把周频面板拆成日频、按 (as_of, ticker) 对齐的训练用面板：Alpha158、基础量价、行业/板块、财务、事件，以及序列张量 seq_raw_f32.npy。",
        producer="T-030 的 build_daily_{base,fnd,seq,sector,sh,events,a158}.py（证据脚本在 docs/work/evidence/T-030/）",
        consumers="T-030 训练（quantmind/research/gpu/data.py、dl.py）、line_a/ridge_scoring.py、line_a/pipeline.py",
        confidence="confirmed", regenerable="是（由 lake/raw 重算，但耗时）",
        notes="a158 每月一个文件，_a158_parts 是分块中间件。",
    ),
    dict(
        id="lake_checkpoints", category="市场数据", title="数据湖写入检查点 / 财务队列",
        includes=[("data", "lake/_checkpoints", None)], excludes=[], must=["fin_queue"],
        purpose="数据湖各序列与财务更新的检查点（每序列一个 json）和逐日 fin_queue parquet，用于断点续跑与审计。",
        producer="quantmind/data/lake.py::CHECKPOINT_DIR、scripts/data_pipeline/update_lake_latest.py、update_fundamentals_latest.py",
        consumers="scripts/data_pipeline/update_*（续跑）、审计脚本",
        confidence="confirmed", regenerable="是（重跑即可重建）",
        notes="体积很小，但不属于行情表，单独列出以免遗漏。",
    ),
    dict(
        id="market_snapshots", category="市场数据", title="季度 PIT 快照（研究用）",
        includes=[("data", "snapshots", None)], excludes=[], must=["daily_basic.parquet", "universe.parquet", "meta.json"],
        purpose="按 as_of 日期冻结的一份 universe + 日线/估值/财务/两融/北向，用于可复现研究与 KB 建库。",
        producer="scripts/backfill_snapshot_v1.py、scripts/backfill_kb_snapshots.py",
        consumers="scripts/build_full_panel.py、scripts/build_daily_price_panel.py、KB 构建与审计脚本",
        confidence="confirmed", regenerable="是（按日重拉/重算）", notes="2019-03 起，2026 年快照最密。",
    ),
    dict(
        id="market_alpha_universe", category="市场数据", title="Alpha 研究universe（成分/财务合并表）",
        includes=[("data", "alpha_universe", None)], excludes=[], must=["alpha_universe.parquet", "fina_indicator_combined"],
        purpose="Alpha 研究用股票池（含 CSI300/500/800 标记）及合并后的财务指标/日频估值，供迁移/对照。",
        producer="研究期脚本（scripts/db_migration/_inspect_parquet.py 引用；原始构建脚本未在仓库）",
        consumers="scripts/db_migration/*（导入 PostgreSQL 校验）", confidence="inferred",
        regenerable="是（从 lake 重算）", notes="",
    ),
    dict(
        id="market_features_daily", category="市场数据", title="日频 alpha 特征切片",
        includes=[("data", "features", None)], excludes=[], must=["alpha_", "regime_features", "top_factors"],
        purpose="按交易日切片的 alpha 特征小表（2025-12 起）与 regime 特征、因子方向/选择结果。",
        producer="scripts/build_features.py、scripts/build_regime_features.py、scripts/analyze_factors.py",
        consumers="scripts/champion_challenger.py、run_sequential_validation.py、quantmind/regime/*",
        confidence="confirmed", regenerable="是", notes="",
    ),
    dict(
        id="market_sim30d", category="市场数据", title="30 日模拟盘选股结果",
        includes=[("data", "sim30d", None)], excludes=[], must=["positions.parquet", "stock_returns.parquet"],
        purpose="30 日持有期模拟的持仓、已实现收益与评分（T-025 一类实验）。",
        producer="scripts/run_30day_sim.py、scripts/optimize_30day_results.py",
        consumers="quantmind/features/{north_flow,text_sentiment,irm_sentiment,analyst_revision}.py、quantmind/iteration/analyzer.py、watchlist/manager.py",
        confidence="confirmed",
        regenerable="是", notes="",
    ),
    dict(
        id="market_iteration", category="市场数据", title="策略迭代轮次记录",
        includes=[("data", "iteration", None)], excludes=[], must=["summary.json", "stock_returns"],
        purpose="自迭代优化器的每轮参数、净值、持仓与总结。",
        producer="scripts/run_iteration.py、quantmind/iteration/*",
        consumers="quantmind/iteration/analyzer.py、comparator.py", confidence="confirmed",
        regenerable="是", notes="",
    ),
    dict(
        id="fwd_shadow_root", category="市场数据", title="前瞻影子数据根 qm_fwd_root",
        includes=[("fwd", "", None)], excludes=[], must=["fwd_root_manifest.json", "panel/sh", "panel/base", "_a158_parts"],
        display_paths=["fwd:20261021..20261023/{main,a158}"],
        purpose="T-030/主线 A 前瞻运行时用的“影子数据根”：只含截止某日的面板/预测/模型副本，按日复制，避免污染主数据。",
        producer="docs/work/evidence/T-036/run_builders_fwd.sh 一类前瞻构建脚本",
        consumers="line_a pipeline 的 model_root（quantmind/line_a/pipeline.py::Ctx.model_root）",
        confidence="confirmed", regenerable="是（从主数据根按日重建）",
        notes="3 天 × (main 2.1G + a158 1.4G)，几乎全是主数据的副本。",
    ),
    # ---------------- 文本与事件 ----------------
    dict(
        id="text_lake", category="文本与事件", title="巨潮公告文本 / PDF",
        includes=[("data", "lake/text", None)], excludes=[], must=["cninfo"],
        sample_exclude=["_logs/", "_checkpoints/", "_seen/", ".log"],
        purpose="巨潮资讯公告元数据与正文（含 PDF 抽取），供事件监控、公告分类、F6/F7 证据检索。",
        producer="T-031 采集脚本、scripts/ingest_research_reports.py、scripts/data_pipeline/*",
        consumers="quantmind/line_a/event_monitor.py、evidence/ann_classifier.py、f6_research.py、harness/tools_data.py",
        confidence="confirmed", regenerable="部分（公告原文可重爬，PDF 重下慢）", notes="",
    ),
    dict(
        id="events_lake", category="文本与事件", title="龙虎榜 / 事件日频表",
        includes=[("data", "lake/events", None)], excludes=[("data", "lake/events_purchased"), ("data", "lake/events_relay")],
        must=["top_list", "_parts"],
        purpose="龙虎榜（top_list）与其它事件明细的按日 parquet，供事件监控和 bypass 队列。",
        producer="T-019 数据下载、scripts/daily_update.py、events/_parts 合并",
        consumers="quantmind/line_a/event_monitor.py、f6_research.py", confidence="confirmed",
        regenerable="是（Tushare 重拉）", notes="events/_parts 是分块中间件。",
    ),
    dict(
        id="events_purchased", category="文本与事件", title="采购的事件数据（闲鱼批次）",
        includes=[("data", "lake/events_purchased", None)], excludes=[], must=["xianyu"],
        purpose="外部采购的事件/公告数据批次（2026-10-22 的 xianyu 包），用于扩展事件覆盖。",
        producer="外部采购后落盘（无仓库脚本）", consumers="事件研究（按需读取）",
        confidence="inferred", regenerable="否（采购数据）", notes="",
    ),
    dict(
        id="events_relay", category="文本与事件", title="券商研报中转数据 report_rc",
        includes=[("data", "lake/events_relay", None)], excludes=[], must=["report_rc"],
        purpose="T-038 的 report_rc 研报/分析师数据中转，供 X4/X5 研究。",
        producer="scripts/data_pipeline/（report_rc 采集）", consumers="quantmind/line_a/p4/*、f6_research",
        confidence="inferred", regenerable="部分（可重拉）", notes="",
    ),
    dict(
        id="text_factors", category="文本与事件", title="文本/北向因子表",
        includes=[("data", "text", None)], excludes=[], must=["announcements", "sentiment", "north_flow", "disclosure"],
        purpose="公告情感、披露意外、北向资金等从文本/事件源算出的因子表。",
        producer="quantmind/features/text_sentiment.py、north_flow.py、irm_sentiment.py、analyst_revision.py 及 scripts/build_sentiment_factor.py",
        consumers="scripts/train_sentiment_agent_v3.py、面板构建", confidence="confirmed",
        regenerable="是（由原始文本/北向重算）", notes="",
    ),
    dict(
        id="loss_signals", category="文本与事件", title="因子失效/损失信号（v4）",
        includes=[("data", "loss_signals_v4", None)], excludes=[], must=["history.jsonl", "factor_health"],
        purpose="Walk-forward 因子健康度、失效信号与动作计划、OOS 预测，用于因子淘汰/换手控制。",
        producer="scripts/screen_short_horizon.py（short_horizon_*）、scripts/survivorship/p63_2_screen.py（fundamental_*）；其它 json 由 survivorship 训练链登记",
        consumers="quantmind/line_a/ridge_scoring.py（读 short_horizon_survivors/fundamental_survivors）、scripts/survivorship/*、db_migration",
        confidence="confirmed",
        regenerable="是（重跑评估）", notes="",
    ),
    dict(
        id="llm_datasets", category="文本与事件", title="DPO / 推荐结果数据",
        includes=[("data", "dpo", None), ("data", "recommendations", None)], excludes=[], must=["synthetic", "top10"],
        purpose="DPO 合成偏好样本与每日 top10 推荐 JSON（展示层可直接消费）。",
        producer="scripts/evaluate_dpo.py、scripts/backfill_recommendations.py",
        consumers="DPO 训练/评估、前端展示", confidence="confirmed", regenerable="是", notes="",
    ),
    dict(
        id="paper_trading", category="文本与事件", title="模拟盘状态与净值",
        includes=[("data", "paper_trading", None), ("data", "paper_trading_20261009", None)],
        excludes=[], must=["strategy_config", "nav_curve", "positions"],
        purpose="旧版模拟盘（2 周/季度前瞻）的配置、持仓、净值与结算；20261009 是某次快照。",
        producer="scripts/paper_trading_sim.py、scripts/settle_forward_positions.py",
        consumers="scripts/track_realized_pnl.py、前端展示", confidence="confirmed",
        regenerable="部分（净值可由行情重算）", notes="",
    ),
    # ---------------- 模型与预测 ----------------
    dict(
        id="gpu_model_matrices", category="模型与预测", title="GPU 训练矩阵 model/v1",
        includes=[("data", "gpu_v1/model", None)], excludes=[], must=[".X.npy", ".meta.parquet", "features.json", "market.parquet"],
        purpose="T-030 的模型就绪矩阵：每月 X.npy（float16 特征）+ meta.parquet（ticker/y20/y63/top1500/sw_l1/seq_idx）+ 市场特征，是 GPU 训练的直接输入。",
        producer="docs/work/evidence/T-030/build_model_ready.py",
        consumers="quantmind/research/gpu/data.py::ModelData、dl.py、line_a/f2f4.py",
        confidence="confirmed", regenerable="是（由 gpu_v1/panel 重建，耗时）",
        notes="X.npy 是最大的可再生中间产物之一。",
    ),
    dict(
        id="gpu_predictions", category="模型与预测", title="GPU 模型折外预测",
        includes=[("data", "gpu_v1/preds", None)], excludes=[], must=["fold_0.parquet"],
        purpose="各模型/种子的 walk-forward 折外预测（fold_*.parquet），用于 ENS 组合、评估与前端展示。",
        producer="T-030 训练脚本（xgb/mlp/tabm/seqfusion/cat/master/…）",
        consumers="line_a/scoring.py、export_reference_contracts.py、bakeoff 评估",
        confidence="confirmed", regenerable="是（重训，代价高）", notes="每个成员一个目录，10 折文件。",
    ),
    dict(
        id="gpu_training_runs", category="模型与预测", title="GPU 训练运行产物（runs）",
        includes=[("data", "gpu_v1/runs", None)], excludes=[], must=[".npy", ".json"],
        purpose="训练过程的权重/日志/中间数组（每个模型一个子目录），用于复现与诊断。",
        producer="T-030 训练脚本", consumers="诊断/复现（非线上读取）",
        confidence="inferred", regenerable="是（重训）", notes="大量 .npy 小文件。",
    ),
    dict(
        id="gpu_forward_models", category="模型与预测", title="冻结的前瞻模型包（ENS 20d/63d）",
        includes=[("data", "gpu_v1/forward_models", None)], excludes=[], must=["manifest.json"],
        coverage_override={"start": "2026-07-30", "end": "2026-10-09",
                           "source": "manifest.json 的 pred_days（20d 全部 / 63d 前段）"},
        purpose="T-034/T-047 冻结的四族模型包（xgb/cat/tabm/seqfusion），主线 A 每日 ens 打分直接加载，不重训。",
        producer="T-034/T-047 冻结脚本", consumers="quantmind/line_a/scoring.py::score_ens20、pipeline.py",
        confidence="confirmed", regenerable="是（重训并重新冻结）", notes="20d_fold18、63d_fold8。",
    ),
    dict(
        id="gpu_diag", category="模型与预测", title="GPU 模型诊断/归因/P0 审计",
        includes=[("data", "gpu_v1/attrib", None), ("data", "gpu_v1/diag", None), ("data", "gpu_v1/p0", None)],
        excludes=[], must=["ridge_repro", "consistency", "attrib"],
        purpose="Ridge 复现、fold 一致性、资源探测、目标金丝雀等 P0 审计证据。",
        producer="T-030 P0/P6 诊断脚本", consumers="审计/报告（非线上）",
        confidence="confirmed", regenerable="是（重跑诊断）", notes="",
    ),
    dict(
        id="bakeoff", category="模型与预测", title="模型 bakeoff / survivorship 实验",
        includes=[("data", "bakeoff", None)], excludes=[], must=["alpha158_asof", "leaderboard", "preds"],
        purpose="Ridge/LGBM/LSTM/Transformer 等模型在 v6/v6.1 上的批量对比：Alpha158 宽表、折外预测、排行榜与稳健性报告。",
        producer="scripts/bakeoff/p3a_alpha158_asof.py、p3b_tabular.py、scripts/survivorship/*",
        consumers="scripts/build_model_comparison_md.py、champion_challenger.py、报告",
        confidence="confirmed", regenerable="是（重算/重训）", notes="2.4G，主要为 alpha158 宽表。",
    ),
    dict(
        id="data_research", category="模型与预测", title="研究性数据（PIT 审计 / T-004 分解）",
        includes=[("data", "research", None)], excludes=[], must=["pit_audit", "seqval"],
        coverage_override={"start": "2019-04-23", "end": "2026-08-29",
                           "source": "抽样 fnd_evaldates/财务原始文件 的 ann_date/as_of"},
        purpose="PIT 审计的原始/结果、T-004 标签缺陷的按板块/序列验证中间件。",
        producer="scripts/audit_*、docs/work/evidence/T-004", consumers="审计报告/研究",
        confidence="inferred", regenerable="部分", notes="",
    ),
    # ---------------- 主线 A 每日产物 ----------------
    dict(
        id="la_runs", category="主线 A 每日产物", title="每日运行产物 runs/<as_of>/",
        includes=[("data", "line_a_v2/runs", None)], excludes=[], must=[
            "f1_instruments", "f2_domains", "f3_ens_20d", "f3_ridge_20d", "f4_candidates", "f5c_risk",
            "bypass_events", "day_", "m_market", "f9_report"],
        purpose="主线 A v2 每个交易日的 F0–F9 产物：市场状态、证券状态、支持域、Ridge/ENS 打分、候选、风险卡、bypass 事件队列、模板报告与运行清单。文件名带任务键哈希，输入/代码变化不覆盖旧产物。",
        producer="scripts/line_a/daily_shadow.sh → quantmind/line_a/pipeline.py::run_day（m_market/f1/f2f4/ridge_scoring/scoring/event_monitor/risk_card/report）",
        consumers="line_a/pipeline.py::run_books/run_research、line_a/mcp_server.py、前端",
        confidence="confirmed", regenerable="是（同输入可重跑；但任务键会变）",
        notes="同一日期有多个哈希文件 = 多次运行/输入变化；不要手工删除。",
    ),
    dict(
        id="la_books", category="主线 A 每日产物", title="账本 books/<as_of>/",
        includes=[("data", "line_a_v2/books", None)], excludes=[], must=["books_summary.json", "holdings_latest", "__nav", "__capacity"],
        purpose="前瞻网格账本：各参考/挑战策略的 NAV、容量、目标持仓、拒单与汇总，F8 账本输出。",
        producer="quantmind/line_a/pipeline.py::run_books（f8_books 计算）",
        consumers="pipeline.py::books_lines（F9 报告）、前端展示",
        confidence="confirmed", regenerable="是（按日重算）", notes="",
    ),
    dict(
        id="la_research", category="主线 A 每日产物", title="研究报告 research/daily/<as_of>/",
        includes=[("data", "line_a_v2/research", None)],
        excludes=[],
        must=["f6_cases.parquet", "f6_plan.parquet", "f7_claims.parquet", "f7_risk_flags.parquet",
              "f9_research.md", "f9_summaries.json", "status.json"],
        purpose="F6 研究案例选择/角色运行、F7 证据 claim 与风险旗标、F9 研究报告与摘要；cases/ 下保留每只股票的 A1–A6 角色 JSON。",
        producer="quantmind/line_a/f6_research.py、pipeline.py::run_research",
        consumers="line_a/mcp_server.py、前端研究页", confidence="confirmed",
        regenerable="是（重跑研究，LLM 成本另计）", notes="_llm_cache 为 LLM 缓存，未纳入 schema 抽样。",
    ),
    dict(
        id="la_snapshots", category="主线 A 每日产物", title="F0 输入快照 snapshots/<as_of>/",
        includes=[("data", "line_a_v2/snapshots", None)], excludes=[], must=["snapshot_"],
        purpose="F0 快照清单：记录当日输入文件的内容哈希、行数、水位与缺失/过期项；是任务键与可复现性的锚点。",
        producer="quantmind/line_a/snapshot.py::build",
        consumers="line_a/pipeline.py（任务键）、审计", confidence="confirmed",
        regenerable="是（按日重建）", notes="",
    ),
    dict(
        id="la_p5", category="主线 A 每日产物", title="P5 扩展域与择时实验",
        includes=[("data", "line_a_v2/p5", None)], excludes=[], must=["x2_", "x12_", "states_"],
        purpose="P5 X2（1500 名外扩展域）与 X12（择时/小盘配额）的净值、容量、状态与汇总。",
        producer="scripts/line_a/run_x*.py（X2/X12）", consumers="P5 报告/前端",
        confidence="confirmed", regenerable="是（重跑实验）", notes="",
    ),
    dict(
        id="la_refs", category="主线 A 每日产物", title="Ridge 参考臂存档",
        includes=[("data", "line_a_v2/refs", None)], excludes=[], must=[".npz"],
        purpose="冻结的 Ridge 20d/63d 最后一折模型（系数/特征名/标准化参数），每日 f3_ridge 直接加载。",
        producer="scripts/line_a/export_reference_contracts.py",
        consumers="quantmind/line_a/ridge_scoring.py::load_ref、pipeline.py",
        confidence="confirmed", regenerable="是（重训并导出）", notes="",
    ),
    dict(
        id="la_jobs", category="主线 A 每日产物", title="任务表 jobs.sqlite",
        includes=[("data", "line_a_v2/jobs.sqlite", 0)], excludes=[], must=[],
        display_paths=["data:line_a_v2/jobs.sqlite"],
        purpose="JobStore 持久化：每个 (stage, as_of, snapshot, code, model) 任务键的状态、重试、产物路径与 sha256；支持断点续跑与并发互斥。",
        producer="quantmind/line_a/jobs.py::JobStore",
        consumers="quantmind/line_a/pipeline.py、catchup.py", confidence="confirmed",
        regenerable="否（运行历史；删了会重跑）", notes="只读打开（mode=ro）抽样表结构。",
    ),
    # ---------------- 评测实验 ----------------
    dict(
        id="la_eval", category="评测实验", title="Agent/Harness 评测（eval/）",
        includes=[("data", "line_a_v2/eval", None)],
        excludes=[],
        must=["summary.json", "results.jsonl", "llm_ledger.jsonl", "cases.json"],
        purpose="按任务号组织的 Agent 评测：A1/X7/X8/X10/X11/T-051/T-054 等的 cases、逐条结果、LLM ledger 与汇总；_aborted_* 为中断留证。",
        producer="scripts/line_a/run_eval_a1.py、run_t051.py、run_t054.py、run_x10.py、run_x11.py、run_x7_x8.py、run_x14_injection.py",
        consumers="评测报告/论文式对比、前端实验页", confidence="confirmed",
        regenerable="是（重跑，LLM 成本另计）", notes="_llm_cache 不计入 schema。",
    ),
    dict(
        id="la_p4", category="评测实验", title="P4 窄模型实验（p4/）",
        includes=[("data", "line_a_v2/p4", None)],
        excludes=[],
        coverage_override={"start": "2019-01-01", "end": "2026-10-16",
                           "source": "x4_v1 年度分片 x4_2019..x4_2026 及其日期列"},
        must=["x4_", "predictions", "gold", "macbert", "score"],
        purpose="T-038/T-049 的 X4 公告分类（规则/DeepSeek/MacBERT/蒸馏）、X5 实体、X6 检索、X13 PDF 抽取、T-054 蒸馏数据的训练集、金标准与分数。",
        producer="scripts/line_a/build_x4_final.sh、x4v21_split.py、x4_hard_examples.py、run_x6.py、run_t054.py、t054_distill_data.py",
        consumers="line_a/evidence/ann_classifier.py、event_monitor.py、T-049 采用决策",
        confidence="confirmed", regenerable="部分（LLM 标注与训练可复现但成本高）",
        notes="2.6G，大头是 4 份 MacBERT 检查点（各约 391M）。",
    ),
    dict(
        id="la_t052", category="评测实验", title="T-052 可执行模拟盘回测",
        includes=[("data", "line_a_v2/t052_sim", None)], excludes=[], must=["primary.json", "grid_summary", "phase_check", "report.md"],
        purpose="T-052 在最近 3/6 个月按 10 万/100 万/1000 万规模的可执行模拟：网格汇总、主结果、阶段检查与报告；v1_before_t053_review 是 T-053 复审前快照。",
        producer="scripts/line_a/run_x*.py / T-052 模拟器（dsh_out/t52 为独立复核）",
        consumers="T-053 复审、前端回测页", confidence="confirmed",
        regenerable="是（重跑模拟）", notes="",
    ),
    dict(
        id="la_dsh_out", category="评测实验", title="外部工程线程输出 dsh_out/",
        includes=[("data", "line_a_v2/dsh_out", None)],
        excludes=[("data", "line_a_v2/dsh_out/t55")], must=["summary", "report"],
        purpose="其他工程线程（t52 复核、t53 复审）的独立产物，与主产物隔离；本次 t55 输出目录自身不计入。",
        producer="各任务脚本（如 scripts/line_a/t52_crosscheck.py）",
        consumers="评审/对照", confidence="confirmed", regenerable="是", notes="t55 的 data_catalog.* 写在本目录的 t55/ 子目录。",
    ),
    # ---------------- 其他 ----------------
    dict(
        id="cache_shared", category="其他", title="KB/上下文共享缓存",
        includes=[("data", "cache", None)], excludes=[], must=["kb_context"],
        coverage_override={"start": "2024-12-31", "end": "2024-12-31",
                           "source": "缓存键的 as_of 日期（抽样文件）"},
        purpose="KB 检索上下文与元数据的文件缓存，避免重复构建。",
        producer="quantmind/kb/*、scripts/build_kb.py", consumers="研究/报告生成",
        confidence="inferred", regenerable="是（缓存）", notes="",
    ),
]

# fix excludes that were written with a glob star (substring match is used)
for _g in GROUPS:
    fixed = []
    for rk, pref in _g.get("excludes", []):
        fixed.append((rk, pref.replace("*", "")))
    _g["excludes"] = fixed

# these groups' file names are build timestamps / scattered ids, not partitions:
# prefer the date-column range of the sampled parquet files.
DATA_COVERAGE = {
    "market_lake_pit", "market_raw_prices", "market_panel", "market_alpha_universe",
    "market_features_daily", "text_lake", "text_factors", "loss_signals",
    "gpu_predictions", "bakeoff",
}


# ----------------------------------------------------------------------------
# group matching
# ----------------------------------------------------------------------------
def file_in_group(f: dict, g: dict) -> bool:
    if f["skip"]:
        return False
    key, rel = f["root"], f["rel"]
    if g.get("match_override") and re.search(g["match_override"], rel):
        return True
    hit = False
    for rk, prefix, maxd in g["includes"]:
        if rk != key:
            continue
        if prefix == "":
            depth = rel.count("/")
            if maxd is None or depth <= maxd:
                hit = True
                break
        elif rel == prefix:
            if maxd is None or maxd >= 0:
                hit = True
                break
        elif rel.startswith(prefix + "/"):
            depth = rel[len(prefix) + 1:].count("/")
            if maxd is None or depth <= maxd:
                hit = True
                break
    if not hit:
        return False
    for rk, prefix in g.get("excludes", []):
        if rk == key and (rel == prefix or rel.startswith(prefix + "/")):
            return False
    return True


# ----------------------------------------------------------------------------
# schema sampling
# ----------------------------------------------------------------------------
def _iso(v):
    if v is None:
        return None
    if isinstance(v, (datetime, date)):
        return v.isoformat()[:10]
    s = str(v)
    m = re.match(r"(20\d{2}-\d{2}-\d{2})", s)
    if m:
        return m.group(1)
    m = re.match(r"(20\d{2})(\d{2})(\d{2})", s)
    if m:
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    return s[:32]


def parquet_date_range(pf: pq.ParquetFile, names: list[str]):
    col = next((c for c in DATE_COLS if c in names), None)
    if col is None:
        return None, None, None
    try:
        mn = mx = None
        for batch in pf.iter_batches(columns=[col], batch_size=262144):
            arr = batch.column(0)
            mm = pc.min_max(arr)
            a, b = mm["min"].as_py(), mm["max"].as_py()
            if a is not None and (mn is None or a < mn):
                mn = a
            if b is not None and (mx is None or b > mx):
                mx = b
        return col, _iso(mn), _iso(mx)
    except Exception as exc:  # pragma: no cover - defensive
        return col, None, f"error: {exc}"


def schema_parquet(path: Path) -> dict:
    pf = pq.ParquetFile(path)
    arrow = pf.schema_arrow
    cols = {name: str(arrow.field(name).type) for name in arrow.names}
    col, dmin, dmax = parquet_date_range(pf, arrow.names)
    return {
        "kind": "parquet", "sample_file": str(path), "size_bytes": path.stat().st_size,
        "rows": pf.metadata.num_rows, "row_groups": pf.metadata.num_row_groups,
        "n_columns": len(cols), "columns": cols,
        "date_column": col, "date_min": dmin, "date_max": dmax,
    }


def schema_json(path: Path) -> dict:
    size = path.stat().st_size
    out = {"kind": "json", "sample_file": str(path), "size_bytes": size}
    if size > 8_000_000:
        out["note"] = "文件过大，未整读；只记录大小"
        return out
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(obj, dict):
            out["top_keys"] = list(obj.keys())[:40]
            out["n_top_keys"] = len(obj)
        elif isinstance(obj, list):
            out["n_items"] = len(obj)
            if obj and isinstance(obj[0], dict):
                out["item_keys"] = list(obj[0].keys())[:30]
        else:
            out["type"] = type(obj).__name__
    except Exception as exc:
        out["error"] = repr(exc)
    return out


def schema_jsonl(path: Path) -> dict:
    out = {"kind": "jsonl", "sample_file": str(path), "size_bytes": path.stat().st_size}
    try:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            first = fh.readline()
            n = 1
            for _ in fh:
                n += 1
        out["n_lines"] = n
        obj = json.loads(first)
        if isinstance(obj, dict):
            out["item_keys"] = list(obj.keys())[:40]
    except Exception as exc:
        out["error"] = repr(exc)
    return out


def schema_md(path: Path) -> dict:
    out = {"kind": "md", "sample_file": str(path), "size_bytes": path.stat().st_size}
    try:
        headings = []
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            for i, line in enumerate(fh):
                if i > 400:
                    break
                if re.match(r"^#{1,4} ", line):
                    headings.append(line.strip()[:120])
        out["headings"] = headings[:25]
    except Exception as exc:
        out["error"] = repr(exc)
    return out


def schema_csv(path: Path) -> dict:
    out = {"kind": "csv", "sample_file": str(path), "size_bytes": path.stat().st_size}
    try:
        with path.open("r", encoding="utf-8", errors="replace", newline="") as fh:
            reader = csv.reader(fh)
            out["header"] = next(reader)
        if path.stat().st_size < 30_000_000:
            with path.open("r", encoding="utf-8", errors="replace") as fh:
                out["n_lines"] = sum(1 for _ in fh)
    except Exception as exc:
        out["error"] = repr(exc)
    return out


def schema_npy(path: Path) -> dict:
    out = {"kind": "npy", "sample_file": str(path), "size_bytes": path.stat().st_size}
    try:
        arr = np.load(path, mmap_mode="r", allow_pickle=False)
        out["shape"] = list(arr.shape)
        out["dtype"] = str(arr.dtype)
    except Exception as exc:
        out["error"] = repr(exc)
    return out


def schema_npz(path: Path) -> dict:
    out = {"kind": "npz", "sample_file": str(path), "size_bytes": path.stat().st_size}
    try:
        z = np.load(path, allow_pickle=False)
        out["arrays"] = {k: list(z[k].shape) for k in z.files}
    except Exception as exc:
        out["error"] = repr(exc)
    return out


def schema_txt(path: Path) -> dict:
    out = {"kind": "txt", "sample_file": str(path), "size_bytes": path.stat().st_size}
    try:
        lines = []
        last = ""
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            for i, line in enumerate(fh):
                if i < 5:
                    lines.append(line.strip())
                if line.strip():
                    last = line.strip()
        out["head"] = [x for x in lines if x][:5]
        m1 = re.match(r"(20\d{2}-\d{2}-\d{2})", out["head"][0]) if out["head"] else None
        m2 = re.match(r"(20\d{2}-\d{2}-\d{2})", last)
        if m1 and m2:
            out["date_min"], out["date_max"] = m1.group(1), m2.group(1)
    except Exception as exc:
        out["error"] = repr(exc)
    return out


def schema_of(path: Path) -> dict:
    ext = path.suffix.lower()
    try:
        if ext == ".parquet":
            return schema_parquet(path)
        if ext == ".json":
            return schema_json(path)
        if ext in (".jsonl", ".ndjson"):
            return schema_jsonl(path)
        if ext in (".md", ".markdown"):
            return schema_md(path)
        if ext == ".txt":
            return schema_txt(path)
        if ext == ".csv":
            return schema_csv(path)
        if ext == ".npy":
            return schema_npy(path)
        if ext == ".npz":
            return schema_npz(path)
    except Exception as exc:  # pragma: no cover - defensive
        return {"kind": ext.lstrip("."), "sample_file": str(path), "error": repr(exc)}
    return {"kind": ext.lstrip(".") or "unknown", "sample_file": str(path),
            "size_bytes": path.stat().st_size, "note": "二进制/未解析"}


def pick_samples(files: list[dict], must: list[str], max_n: int = 8,
                 sample_exclude: list[str] | None = None) -> list[dict]:
    chosen: list[dict] = []
    seen: set[str] = set()
    sample_exclude = sample_exclude or []
    pool = [f for f in files if not any(x in f["rel"] for x in sample_exclude)] or files

    def add(f):
        if f["abs"] not in seen:
            seen.add(f["abs"])
            chosen.append(f)

    # 1) must-have substrings; prefer exact base name, then prefix, then parquet
    for needle in must:
        hits = [f for f in pool if needle in f["rel"]]
        if not hits:
            continue
        exact = [f for f in hits if f["name"] == needle]
        prefix = [f for f in hits if f["name"].startswith(needle)]
        hits = exact or prefix or hits
        pq_hits = [f for f in hits if f["name"].lower().endswith(".parquet")]
        add(max(pq_hits or hits, key=lambda f: (f["mtime"], f["size"])))
    # 2) largest / most common normalized patterns, with extension diversity
    by_pat: dict[str, list[dict]] = defaultdict(list)
    for f in pool:
        by_pat[norm_name(f["name"])].append(f)
    pats = sorted(by_pat.items(), key=lambda kv: (-len(kv[1]), -max(x["size"] for x in kv[1])))
    quotas = {".parquet": 4, ".json": 2, ".md": 1, ".jsonl": 1, ".csv": 1, ".npy": 1, ".npz": 1}
    for pat, fs in pats:
        ext = Path(fs[0]["name"]).suffix.lower()
        if quotas.get(ext, 0) > 0 and len(chosen) < max_n:
            add(max(fs, key=lambda f: f["mtime"]))
            quotas[ext] -= 1
    for pat, fs in pats:
        if len(chosen) >= max_n:
            break
        add(max(fs, key=lambda f: f["mtime"]))
    return chosen[:max_n]


# ----------------------------------------------------------------------------
# coverage
# ----------------------------------------------------------------------------
def _valid_date(y, m, d):
    try:
        return date(int(y), int(m), int(d))
    except ValueError:
        return None


def dates_from_names(files: list[dict]):
    full, months, years = [], [], []
    rx_full = re.compile(r"(20\d{2})[-_]?(\d{2})[-_]?(\d{2})")
    rx_month = re.compile(r"(20\d{2})-(\d{2})(?![-_]?\d)")
    rx_year = re.compile(r"(?<![\d-])(20\d{2})(?![\d-])")
    for f in files:
        rel = f["rel"]
        for m in rx_full.finditer(rel):
            dt = _valid_date(*m.groups())
            if dt:
                full.append(dt)
        for m in rx_month.finditer(rel):
            try:
                months.append(date(int(m.group(1)), int(m.group(2)), 1))
            except ValueError:
                pass
        for m in rx_year.finditer(rel):
            years.append(int(m.group(1)))
    return full, months, years


def month_end(d: date) -> date:
    if d.month == 12:
        return date(d.year, 12, 31)
    return date(d.year, d.month + 1, 1) - timedelta(days=1)


def build_coverage(files: list[dict], schemas: list[dict], mode: str = "auto") -> dict:
    full, months, years = dates_from_names(files)
    full = [d for d in full if 2015 <= d.year <= 2030]
    months = [d for d in months if 2015 <= d.year <= 2030]
    years = [y for y in years if 2015 <= y <= 2030]
    data_ranges = [(s.get("date_min"), s.get("date_max"), s.get("date_column")) for s in schemas
                   if s.get("date_min") and s.get("date_max") and len(str(s["date_min"])) == 10]
    primary = [r for r in data_ranges if r[2] in PRIMARY_DATE_COLS]
    if primary:
        data_ranges = primary
    out = {}
    file_range = None
    if full or months:
        starts, ends = [], []
        if full:
            starts.append(min(full).isoformat())
            ends.append(max(full).isoformat())
        if months:
            starts.append(min(months).isoformat())
            me = month_end(max(months)).isoformat()
            ends.append(me)
        start = min(starts)
        end = max(ends)
        if full and months and max(months) <= max(full):
            end = max(full).isoformat()
        file_range = (start, end, "文件名/目录名中的完整日期/年月")
    elif years:
        file_range = (f"{min(years)}-01-01", f"{max(years)}-12-31", "文件名中的年份（推测）")
    data_range = None
    if data_ranges:
        data_range = (min(r[0] for r in data_ranges), max(r[1] for r in data_ranges),
                      "抽样 parquet 日期列")
    # mode=file: partition names are authoritative (monthly panels);
    # mode=data: file names are build timestamps / scattered ids, data dates win.
    if mode == "data" and data_range:
        out["start"], out["end"], out["source"] = data_range
    elif mode == "file" and file_range:
        out["start"], out["end"], out["source"] = file_range
    elif data_range and file_range:
        # prefer the wider, dated range
        fs, fe, _ = file_range
        ds, de, _ = data_range
        if ds < fs and de >= fe:
            out["start"], out["end"], out["source"] = data_range
        elif ds <= fs and de <= fe:
            out["start"], out["end"], out["source"] = file_range
        else:
            out["start"] = min(fs, ds)
            out["end"] = max(fe, de)
            out["source"] = "文件名日期 ∪ 抽样日期列"
    elif file_range:
        out["start"], out["end"], out["source"] = file_range
    elif data_range:
        out["start"], out["end"], out["source"] = data_range
    else:
        out["start"] = out["end"] = None
        out["source"] = "未发现日期线索"
    if file_range:
        out["file_date_min"], out["file_date_max"] = file_range[0], file_range[1]
    if data_range:
        out["sample_date_min"], out["sample_date_max"] = data_range[0], data_range[1]
    return out


# ----------------------------------------------------------------------------
# file / dir aggregation
# ----------------------------------------------------------------------------
def human_bytes(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024 or unit == "TB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024
    return f"{n:.1f} TB"


def dir_index(files: list[dict], min_bytes: int = 5_000_000, max_depth: int = 2) -> list[dict]:
    agg: dict[tuple[str, str], list[int]] = {}
    for f in files:
        parts = f["rel"].split("/")[:-1]
        for i in range(1, len(parts) + 1):
            key = (f["root"], "/".join(parts[:i]))
            a = agg.setdefault(key, [0, 0])
            a[0] += f["size"]
            a[1] += 1
    out = []
    for (root, rel), (size, n) in agg.items():
        depth = rel.count("/") + 1
        if size < min_bytes and depth >= max_depth:
            continue
        out.append({"root": root, "path": rel, "size_bytes": size, "n_files": n,
                    "depth": depth})
    return sorted(out, key=lambda x: -x["size_bytes"])


REGEN_RULES = [
    (r"/lake/_backup|/lake/_quarantine", "数据湖备份/隔离副本（推测可重建）"),
    (r"^/panel/", "因子面板（推测可由 lake 重算）"),
    (r"/gpu_v1/panel/_a158_parts/", "A158 分块中间件（推测可重建）"),
    (r"/gpu_v1/model/v1/.*\.X\.npy$", "训练矩阵中间件（推测可由面板重建）"),
    (r"/gpu_v1/(runs|preds|panel|model|seq|diag|attrib|p0)(/|$)", "GPU 训练/预测中间产物（推测可由面板重训/重算）"),
    (r"/p4/", "P4 实验/模型检查点（推测可重跑/重训）"),
    (r"/bakeoff/", "模型对比实验产物（推测可重算）"),
    (r"/qlib_cn_daily", "Qlib dump（推测可由 panel 重建）"),
    (r"/line_a_v2/(eval|t052_sim|dsh_out)(/|$)", "评测/回测/工作线程产物（可重跑）"),
    (r"/snapshots/(20\d{2})", "季度快照（推测可由 lake 重建）"),
    (r"/dsh_out/", "工作线程产物（可重跑）"),
    (r"/sim30d/|/iteration/", "模拟/迭代产物（推测可重跑）"),
    (r"/_llm_cache/", "LLM 缓存"),
    (r"/cache/", "缓存"),
]


def regen_hint(path: str, root: str = "") -> str:
    if root == "fwd":
        return "影子数据根副本（推测可由主数据根重建）"
    for rx, label in REGEN_RULES:
        if re.search(rx, path) or re.search(rx, path + "/"):
            return label
    return ""


# ----------------------------------------------------------------------------
# jobs.sqlite
# ----------------------------------------------------------------------------
def inspect_sqlite(path: Path) -> dict:
    out = {"kind": "sqlite", "sample_file": str(path), "size_bytes": path.stat().st_size}
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
        tbls = [r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        out["tables"] = {}
        for t in tbls:
            cols = [{"name": r[1], "type": r[2], "notnull": bool(r[3]), "pk": bool(r[5])}
                    for r in con.execute(f"PRAGMA table_info('{t}')")]
            try:
                n = con.execute(f"SELECT COUNT(*) FROM '{t}'").fetchone()[0]
            except Exception:
                n = None
            out["tables"][t] = {"n_columns": len(cols), "columns": cols, "rows": n}
        try:
            out["indexes"] = [r[0] for r in con.execute(
                "SELECT name FROM sqlite_master WHERE type='index' AND name NOT LIKE 'sqlite_%'")]
        except Exception:
            pass
        con.close()
    except Exception as exc:
        out["error"] = repr(exc)
    return out


# ----------------------------------------------------------------------------
# code layout
# ----------------------------------------------------------------------------
def code_layout() -> dict:
    out = {}
    for rel in ["quantmind", "scripts", "configs", "docs/work/tasks"]:
        base = REPO_T035 / rel
        if not base.exists():
            out[rel] = {"exists": False}
            continue
        dirs, files = [], []
        try:
            for e in sorted(base.iterdir(), key=lambda p: p.name):
                if e.is_dir():
                    if e.name in {"__pycache__", ".ipynb_checkpoints"}:
                        continue
                    dirs.append(e.name)
                elif e.is_file():
                    if any(p in e.name.lower() for p in SKIP_NAME_PARTS):
                        continue
                    files.append(e.name)
        except OSError as exc:
            out[rel] = {"exists": True, "error": str(exc)}
            continue
        out[rel] = {"exists": True, "dirs": dirs, "files": files,
                    "n_dirs": len(dirs), "n_files": len(files)}
    # task index: T-0xx title
    tasks = {}
    if TASK_DOCS.exists():
        for p in sorted(TASK_DOCS.glob("T-*.md")):
            try:
                with p.open("r", encoding="utf-8", errors="replace") as fh:
                    first = fh.readline().strip()
                tasks[p.stem] = first.lstrip("# ").strip()
            except OSError:
                pass
    out["task_index"] = tasks
    return out


# ----------------------------------------------------------------------------
# markdown
# ----------------------------------------------------------------------------
def entry_md_table(entries):
    lines = ["| 条目 | 路径 | 体积 | 文件数 | 覆盖 | 主要模式 | 用途 |",
             "|---|---|---:|---:|---|---|---|"]
    for e in entries:
        cov = e["coverage"]
        cov_s = f"{cov.get('start') or '?'} → {cov.get('end') or '?'}"
        pats = "<br>".join(p["pattern"] for p in e["patterns"][:3])
        paths = "<br>".join(f"`{p}`" for p in e["paths"])
        purpose = e["purpose"].replace("|", "\\|")
        if len(purpose) > 120:
            purpose = purpose[:117] + "…"
        lines.append(f"| {e['title']} | {paths} | {human_bytes(e['size_bytes'])} | {e['n_files']:,} | {cov_s} | {pats} | {purpose} |")
    return lines


def sample_md(s: dict) -> list[str]:
    lines = [f"- `{s['sample_file']}`"]
    if s.get("rows") is not None:
        lines[0] += f" — {s['rows']:,} 行 × {s.get('n_columns')} 列"
    elif s.get("n_lines") is not None:
        lines[0] += f" — {s['n_lines']:,} 行"
    if s.get("date_column"):
        lines.append(f"  - 日期列 `{s['date_column']}`：{s.get('date_min')} → {s.get('date_max')}")
    if s.get("columns"):
        cols = list(s["columns"].items())
        head = ", ".join(f"`{k}`:{v}" for k, v in cols[:14])
        if len(cols) > 14:
            head += f" …（共 {len(cols)} 列）"
        lines.append(f"  - 列：{head}")
    if s.get("top_keys"):
        lines.append("  - 顶层键：" + ", ".join(f"`{k}`" for k in s["top_keys"][:20]))
    if s.get("item_keys"):
        lines.append("  - 元素键：" + ", ".join(f"`{k}`" for k in s["item_keys"][:20]))
    if s.get("headings"):
        lines.append("  - 标题：" + " / ".join(s["headings"][:8]))
    if s.get("header"):
        lines.append("  - 表头：" + ", ".join(s["header"][:20]))
    if s.get("arrays"):
        lines.append("  - 数组：" + ", ".join(f"`{k}`{tuple(v)}" for k, v in s["arrays"].items()))
    if s.get("shape"):
        lines.append(f"  - shape={s['shape']} dtype={s.get('dtype')}")
    if s.get("error"):
        lines.append(f"  - 抽样失败：`{s['error']}`")
    return lines


def render_md(cat: dict) -> str:
    L = []
    L.append("# QuantMind 数据清单（T-055）")
    L.append("")
    L.append(f"生成时间：{cat['generated_at']}　·　脚本：`scripts/line_a/t55_inventory.py`")
    L.append("")
    L.append("> 只读盘点。parquet 的列名/类型/行数来自 footer 元数据，日期范围只读日期列；"
             "json/md 只读最新一份做结构抽样。`_llm_cache`、`.env*`、`*secret*`、`*credential*`、"
             "`account_profiles.yaml` 未读取（缓存目录只计入体积）。")
    L.append("")
    t = cat["totals"]
    L.append("## 总览")
    L.append("")
    L.append("| 根 | 体积 | 文件数 |")
    L.append("|---|---:|---:|")
    for r in cat["roots"]:
        L.append(f"| `{r['path']}` | {human_bytes(r['bytes'])} | {r['files']:,} |")
    L.append(f"| **合计** | **{human_bytes(t['bytes'])}** | **{t['files']:,}** |")
    L.append("")
    L.append(f"- 目录数：{t['n_dirs']:,}；跳过/未解析的缓存目录："
             + ", ".join(f"`{k}`×{v}" for k, v in t["skipped_dirs"].items())
             + f"（约 {human_bytes(t.get('skipped_bytes', 0))}，只计入总量、不解析内容）。")
    L.append(f"- 数据条目（catalog entries）：{len(cat['entries'])} 个，覆盖 {len(cat['categories'])} 个分组。")
    L.append("- 体积按 1024 进制显示（与 `du -h` 的 G 一致；脚本 JSON 里是精确的 `size_bytes`）。")
    L.append("")
    L.append("## 怎么读这份清单")
    L.append("")
    L.append("- **coverage** 的 `source` 说明范围来自哪里：文件名/目录名里的日期（含月分区），"
             "或抽样 parquet 的日期列；两者都会写进 JSON（`file_date_min/max`、`sample_date_min/max`）。")
    L.append("- **purpose/producer/consumers** 中标注 `推测` 的条目没有找到直接写入代码，"
             "依据是目录名、文件名或文档；`confirmed` 表示在 `qm-t035/quantmind` 或 `scripts` 里找到读写引用。")
    L.append("- `regenerable` 是“能否由上游数据/代码重算”的判断，**不代表可以删除**；"
             "删除前先看是否有任务/审计依赖。")
    L.append("- 每个条目的结构抽样最多 8 个文件模式；重点模式（如 `f1..f9`、`day_*`、`a158/base/sh`）强制纳入。")
    L.append("")

    for cat_name in cat["categories"]:
        entries = [e for e in cat["entries"] if e["category"] == cat_name]
        L.append(f"## {cat_name}")
        L.append("")
        L.extend(entry_md_table(entries))
        L.append("")
        # details for entries that carry schema samples
        for e in entries:
            L.append(f"### {e['title']}")
            L.append("")
            L.append(f"- 路径：`{'`, `'.join(e['paths'])}`")
            L.append(f"- 体积 / 文件数：{human_bytes(e['size_bytes'])} / {e['n_files']:,}")
            cov = e["coverage"]
            L.append(f"- 覆盖：{cov.get('start')} → {cov.get('end')}（{cov.get('source')}）")
            if cov.get("sample_date_min"):
                L.append(f"- 抽样文件日期列范围：{cov['sample_date_min']} → {cov['sample_date_max']}")
            L.append(f"- 用途：{e['purpose']}")
            L.append(f"- 生产者：{e['producer']}")
            L.append(f"- 消费者：{e['consumers']}")
            L.append(f"- 置信度：{e['confidence']}；可再生：{e['regenerable']}")
            if e.get("notes"):
                L.append(f"- 备注：{e['notes']}")
            if e.get("patterns"):
                L.append("- 主要文件模式：" + "; ".join(
                    f"`{p['pattern']}`×{p['count']}" for p in e["patterns"][:6]))
            if e.get("schema"):
                L.append("- 结构抽样：")
                for s in e["schema"]:
                    for line in sample_md(s):
                        L.append("  " + line)
            L.append("")

    # code layout (before the final size section)
    L.append("## 附：代码目录结构（只读）")
    L.append("")
    for rel, v in cat["code_structure"].items():
        if rel == "task_index":
            continue
        if not v.get("exists"):
            L.append(f"- `{rel}`：不存在")
            continue
        L.append(f"- `{rel}`：{v['n_dirs']} 个子目录，{v['n_files']} 个文件")
        if v.get("dirs"):
            L.append("  - 子目录：" + ", ".join(f"`{d}`" for d in v["dirs"]))
    L.append("")
    L.append(f"- 任务卡：{len(cat['code_structure'].get('task_index', {}))} 个（T-001…），标题见 `data_catalog.json → code_structure.task_index`。")
    L.append("")

    # 体积大头（按任务要求放在最后一节）
    L.append("## 体积大头（Top 15）")
    L.append("")
    L.append("### 顶层目录（depth 1，完整子树）")
    L.append("")
    L.append("| # | 目录 | 体积 | 文件数 | 可再生性（推测） |")
    L.append("|---:|---|---:|---:|---|")
    for i, d in enumerate(cat["top_roots"], 1):
        L.append(f"| {i} | `{d['root']}:{d['path']}` | {human_bytes(d['size_bytes'])} | {d['n_files']:,} | {d.get('regen') or '—'} |")
    L.append("")
    L.append("### 二级目录（depth 2，按完整子树聚合）")
    L.append("")
    L.append("| # | 目录 | 体积 | 文件数 | 可再生性（推测） |")
    L.append("|---:|---|---:|---:|---|")
    for i, d in enumerate(cat["top_dirs"], 1):
        L.append(f"| {i} | `{d['root']}:{d['path']}` | {human_bytes(d['size_bytes'])} | {d['n_files']:,} | {d.get('regen') or '—'} |")
    L.append("")
    L.append("### 单文件")
    L.append("")
    L.append("| # | 文件 | 体积 | 可再生性（推测） |")
    L.append("|---:|---|---:|---|")
    for i, f in enumerate(cat["top_files"], 1):
        L.append(f"| {i} | `{f['root']}:{f['path']}` | {human_bytes(f['size_bytes'])} | {f.get('regen') or '—'} |")
    L.append("")
    L.append("说明：`_backup_*`、`gpu_v1/panel/_a158_parts`、`gpu_v1/model/v1/*.X.npy`、"
             "`gpu_v1/runs`、`p4/*/macbert_*`、`bakeoff`、`qm_fwd_root`、`dsh_out` 基本都是"
             "**可再生的中间产物/副本**（推测，依据目录名与代码引用）；`lake/*.parquet`、"
             "`lake_pit`、`events_purchased`、`snapshots` 则是较难重得的源数据/冻结快照。")
    L.append("")
    return "\n".join(L)


# ----------------------------------------------------------------------------
# main
# ----------------------------------------------------------------------------
def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-dir", type=Path, default=OUT_DIR)
    ap.add_argument("--max-samples", type=int, default=8)
    ap.add_argument("--fast", action="store_true", help="跳过日期列 min/max 读取")
    args = ap.parse_args()
    args.out_dir.mkdir(parents=True, exist_ok=True)

    started = time.time()
    print("[1/4] walking roots …", flush=True)
    all_files, root_stats = [], []
    for root, key in [(DATA_ROOT, "data"), (FWD_ROOT, "fwd")]:
        fs, st = scan_root(root, key)
        all_files.extend(fs)
        root_stats.append({"path": str(root), "files": st["files"], "bytes": st["bytes"],
                           "parsed_files": st["parsed_files"], "parsed_bytes": st["parsed_bytes"],
                           "walk_seconds": st["walk_seconds"],
                           "skipped_dirs": st["skipped_dirs"],
                           "skipped_bytes": st["skipped_bytes"],
                           "skipped_files": st["skipped_files"]})
        print(f"    {root}: {st['files']:,} files, {human_bytes(st['bytes'])}, {st['walk_seconds']}s", flush=True)

    live = [f for f in all_files if not f["skip"]]
    print(f"    live files: {len(live):,}", flush=True)

    print("[2/4] classifying groups …", flush=True)
    entries = []
    for g in GROUPS:
        files = [f for f in live if file_in_group(f, g)]
        if not files:
            print(f"    [warn] empty group {g['id']}", file=sys.stderr)
            continue
        size = sum(f["size"] for f in files)
        ext = Counter(Path(f["name"]).suffix.lower() or "<none>" for f in files)
        pats = defaultdict(lambda: {"count": 0, "bytes": 0, "example": ""})
        for f in files:
            p = norm_name(f["name"])
            pats[p]["count"] += 1
            pats[p]["bytes"] += f["size"]
            if not pats[p]["example"]:
                pats[p]["example"] = f["rel"]
        top_pats = sorted(pats.items(), key=lambda kv: (-kv[1]["count"], -kv[1]["bytes"]))[:10]
        samples = pick_samples(files, g.get("must", []), max_n=args.max_samples,
                               sample_exclude=g.get("sample_exclude"))
        schemas = []
        for f in samples:
            if args.fast and Path(f["name"]).suffix.lower() == ".parquet":
                try:
                    pf = pq.ParquetFile(f["abs"])
                    schemas.append({"kind": "parquet", "sample_file": f["abs"],
                                    "size_bytes": f["size"], "rows": pf.metadata.num_rows,
                                    "n_columns": len(pf.schema_arrow.names),
                                    "columns": {n: str(pf.schema_arrow.field(n).type) for n in pf.schema_arrow.names}})
                    continue
                except Exception:
                    pass
            schemas.append(schema_of(Path(f["abs"])))
        cov = g.get("coverage_override") or build_coverage(
            files, schemas,
            g.get("coverage_from") or ("data" if g["id"] in DATA_COVERAGE else "auto"))
        abs_roots = []
        for rk, pref, _maxd in g["includes"]:
            base = DATA_ROOT if rk == "data" else FWD_ROOT
            abs_roots.append(str(base / pref) if pref else str(base))
        if not abs_roots:
            abs_roots = [str(DATA_ROOT / "lake")]
        entry = {
            "id": g["id"], "category": g["category"], "title": g["title"],
            "path": (g.get("display_paths") or [""])[0] or f"{g['includes'][0][0]}:{g['includes'][0][1] or '.'}",
            "abs_roots": abs_roots,
            "paths": g.get("display_paths") or [
                f"{rk}:{pref or '.'}" + ("" if maxd is None else f" (depth<={maxd})")
                for rk, pref, maxd in g["includes"]] or [g.get("match_override", "")],
            "size_bytes": size, "n_files": len(files),
            "file_types": dict(ext.most_common()),
            "patterns": [{"pattern": k, "count": v["count"], "bytes": v["bytes"], "example": v["example"]}
                         for k, v in top_pats],
            "coverage": cov,
            "schema": schemas,
            "purpose": g["purpose"], "producer": g["producer"], "consumers": g["consumers"],
            "confidence": g["confidence"], "regenerable": g["regenerable"],
            "notes": g.get("notes", ""),
        }
        entries.append(entry)
        print(f"    {g['id']}: {entry['n_files']:,} files, {human_bytes(size)}, "
              f"{len(schemas)} samples, {cov.get('start')}..{cov.get('end')}", flush=True)

    # jobs.sqlite special entry already via group; but ensure schema even if not sampled
    for e in entries:
        if e["id"] == "la_jobs":
            js = inspect_sqlite(DATA_ROOT / "line_a_v2/jobs.sqlite")
            e["schema"] = [js]
            e["coverage"] = {"start": None, "end": None, "source": "运行时间戳在表内，未用于覆盖"}

    print("[3/4] aggregating sizes …", flush=True)
    total_bytes = sum(st["bytes"] for st in root_stats)
    total_files = sum(st["files"] for st in root_stats)
    n_live = sum(st["parsed_files"] for st in root_stats)
    di = dir_index(all_files)
    top_roots = []
    for d in di:
        if d["depth"] != 1:
            continue
        dd = dict(d)
        dd["regen"] = regen_hint(f"/{d['path']}", d["root"])
        top_roots.append(dd)
        if len(top_roots) >= 15:
            break
    depth2 = [d for d in di if d["depth"] == 2 and d["size_bytes"] > 0]
    seen = set()
    top_dirs = []
    for d in depth2:
        if d["path"] in seen:
            continue
        seen.add(d["path"])
        dd = dict(d)
        dd["regen"] = regen_hint(f"/{d['path']}", d["root"])
        top_dirs.append(dd)
        if len(top_dirs) >= 15:
            break
    top_files = []
    for f in sorted(all_files, key=lambda x: -x["size"])[:15]:
        top_files.append({"root": f["root"], "path": f["rel"], "size_bytes": f["size"],
                          "regen": regen_hint(f"/{f['rel']}", f["root"])})

    skip_bytes = sum(sum(st.get("skipped_bytes", {}).values()) for st in root_stats)
    skipped_dirs_total = Counter()
    for st in root_stats:
        for k, v in st.get("skipped_dirs", {}).items():
            skipped_dirs_total[k] += v

    categories = []
    for e in entries:
        if e["category"] not in categories:
            categories.append(e["category"])

    cat = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "generator": "scripts/line_a/t55_inventory.py",
        "generated_from": str(Path(__file__).resolve()),
        "roots": root_stats,
        "totals": {"bytes": total_bytes, "files": total_files,
                   "n_dirs": len({(f["root"], "/".join(f["rel"].split("/")[:-1])) for f in all_files}),
                   "skipped_dirs": dict(skipped_dirs_total),
                   "skipped_bytes": skip_bytes,
                   "n_live_files": n_live,
                   "elapsed_seconds": round(time.time() - started, 1)},
        "categories": categories,
        "entries": entries,
        "top_roots": top_roots,
        "top_dirs": top_dirs,
        "top_files": top_files,
        "directory_index": di,
        "code_structure": code_layout(),
    }

    print("[4/4] writing outputs …", flush=True)
    (args.out_dir / "data_catalog.json").write_text(
        json.dumps(cat, ensure_ascii=False, indent=1), encoding="utf-8")
    (args.out_dir / "data_catalog.md").write_text(render_md(cat), encoding="utf-8")
    print(f"done: {args.out_dir}/data_catalog.json ({human_bytes((args.out_dir / 'data_catalog.json').stat().st_size)})", flush=True)
    print(f"      {args.out_dir}/data_catalog.md ({human_bytes((args.out_dir / 'data_catalog.md').stat().st_size)})", flush=True)
    print(f"elapsed {time.time() - started:.1f}s", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
