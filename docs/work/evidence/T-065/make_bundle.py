"""把 T-064 滑点实测与 T-065 训练要用的代码打成一个 zip，供 Colab 使用；并生成两个笔记本。

只带用得到的模块，原样复制；各级包的 __init__.py 换成空文件（项目原来的会牵出 akshare、sqlalchemy 等无关依赖）。
用法：python docs/work/evidence/T-065/make_bundle.py <输出目录>
"""
from __future__ import annotations

import json
import subprocess
import sys
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
MODULES = [
    "quantmind/backtest/wf_costs.py", "quantmind/execution/nav_engine.py", "quantmind/execution/nav_turnover.py",
    "quantmind/execution/nav_stratified.py", "quantmind/features/analyst_revision.py", "quantmind/research/gpu/metrics.py",
    *(f"quantmind/research/a1min/{m}.py" for m in ("lake_nonprice", "limits", "market", "scores", "signals", "slippage", "staggered")),
    *(f"quantmind/research/info/{m}.py" for m in ("analyst", "filings", "model", "packs", "panel", "text")),
    "docs/work/evidence/T-064/run_nav.py", "docs/work/evidence/T-065/run_info.py",
]
#: 与开发、测试时相同的版本
REQUIREMENTS = ["numpy==2.0.2", "pandas==2.3.3", "pyarrow==23.0.1", "scipy==1.17.1", "scikit-learn==1.9.1", "lightgbm==4.7.0",
                "zstandard==0.26.0", "pyyaml"]
QLIB_URL = "https://github.com/chenditc/investment_data/releases/download/2026-12-21/qlib_bin.tar.gz"
QLIB_SHA = "3d90ff535eba8ce16ba46e257d2345ff886cd0d93da5a8a3a4aa6d596e90aa69"
RESULTS = "quantmind_data/A1min/claude_results"          # v1 分数所在的文件夹
FOLDER = f"{RESULTS}/T-064_T-065_20261224"

SETUP = f'''# 1. 挂载 Drive，装好与开发时相同版本的依赖
from google.colab import drive
drive.mount("/content/drive")
import os, subprocess, zipfile
DRIVE = "/content/drive/MyDrive"
BASE = f"{{DRIVE}}/{FOLDER}"
CODE, PY = "/content/code", "/content/env/bin/python"
assert os.path.exists(f"{{BASE}}/code_bundle.zip"), f"找不到 {{BASE}}/code_bundle.zip"
zipfile.ZipFile(f"{{BASE}}/code_bundle.zip").extractall(CODE)

def sh(cmd, log=None):
    """边跑边显示；失败就停下，日志留在 Drive。"""
    f = open(log, "a") if log else None
    p = subprocess.Popen(cmd, shell=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, cwd=CODE, env=dict(os.environ, PYTHONPATH=CODE))
    for line in p.stdout:
        print(line, end="", flush=True)
        if f:
            f.write(line)
            f.flush()
    assert p.wait() == 0, "这一步失败了，把上面的报错发给我"

if not os.path.exists(PY):
    sh("pip -q install uv && uv venv -q --python 3.11 /content/env && uv pip install -q --python " + PY + " {' '.join(REQUIREMENTS)}")
sh(PY + " -c 'import lightgbm, pandas, sklearn; print(\\"环境就绪\\", lightgbm.__version__, pandas.__version__, sklearn.__version__)'; nproc; free -g | head -2")'''

TRAIN = [
    ("md", f"""# T-065 信息模型：研报 + 财报 + 公告，与 v1 融合

**怎么用**：菜单「代码执行程序 → 全部运行」，按提示授权 Drive。普通 CPU 运行时就够，不需要 GPU。大约 2 小时，页面保持打开。

**它会做什么**
1. 从 `quantmind_coldstore/2026-11/packs` 里**只读**四个备份包，取出研报、财报、预告、公告标题；
2. 训练信息模型，与 v1 融合；再把信息随机换给别的股票重训 20 次，确认增量不是碰巧；
3. 在项目净值引擎里比较 v1 与融合后的 v2（2021 – 2025 上半年）。

**它不会做什么**：不改、不删任何已有文件；不读 2025-07-01 以后的价格和分数（留出期）。

结果写到 `{FOLDER}/results_T-065/`。中途断开也没关系，重新「全部运行」会从断点继续（每训练完一个模型就存盘）。规则在代码包的 `T-065-prereg.md` 里，运行前已经写定。"""),
    ("code", SETUP),
    ("code", f'''# 2. 公开日线（约 576 MB），核对校验值后解压
import hashlib
if not os.path.exists("/content/qlib/qlib_bin/calendars/day.txt"):
    sh("mkdir -p /content/qlib && curl -sSL -o /content/qlib/q.tar.gz {QLIB_URL}")
    h = hashlib.sha256()
    with open("/content/qlib/q.tar.gz", "rb") as f:
        for b in iter(lambda: f.read(1 << 22), b""):
            h.update(b)
    assert h.hexdigest() == "{QLIB_SHA}", "日线数据包校验值不一致"
    sh("tar -xzf /content/qlib/q.tar.gz -C /content/qlib && rm /content/qlib/q.tar.gz")
print("日线就绪")'''),
    ("code", f'''# 3. 取数 → 训练 → 引擎评估（断点续跑）
OUT = f"{{BASE}}/results_T-065"
os.makedirs(OUT, exist_ok=True)
sh(f"{{PY}} docs/work/evidence/T-065/run_info.py all --packs {{DRIVE}}/quantmind_coldstore/2026-11/packs --v1 {{DRIVE}}/{RESULTS} "
   f"--qlib /content/qlib/qlib_bin --out {{OUT}} --threads {{os.cpu_count()}} --workers {{os.cpu_count()}}", log=f"{{OUT}}/log.txt")'''),
    ("code", '''# 4. 结果
import json
ic = json.load(open(f"{OUT}/ic.json"))["segments"]["2021_2025H1"]
nav = json.load(open(f"{OUT}/nav.json"))["variants"]
print("判定：", json.load(open(f"{OUT}/verdict.json")))
for k, v in ic["rank_ic_20d"].items():
    print(f"20 日 RankIC  {k:12s} {v['mean']:+.4f}  分年 " + " ".join(f"{y}:{x:+.3f}" for y, x in v["yearly"].items()))
for k, v in ic["ic_minus_v1"].items():
    print(f"相对 v1 的增量  {k:12s} {v['mean']:+.4f}  95% 区间 {[round(x, 4) for x in v['ci95_block20']]} / {[round(x, 4) for x in v['ci95_block60']]}")
for k, v in nav.items():
    c = v["composite"]
    print(f"引擎 {k}: 年化净超额 {c['ann_net_excess']:+.2%}  IR {c['information_ratio']:.2f}  相对回撤 {c['max_relative_wealth_drawdown']:.1%}")
print("完成。回到对话里告诉我一声，我来读结果、写报告。")'''),
]
SLIP = [
    ("md", f"""# T-064 滑点实测：用 1 分钟线检验"按开盘价成交"

**怎么用**：菜单「代码执行程序 → 全部运行」，按提示授权 Drive。普通 CPU 运行时即可。要顺序读约 27 GB 的分钟线，预计 30 – 60 分钟。

**它会做什么**：拿 v1 在 2021 – 2025 上半年的真实模拟成交（27 万笔），去分钟线里看开盘后 5 / 15 / 30 / 60 分钟的成交均价，和开盘价比。
只读 `quantmind_data/A1min/parquet_tar`，不改任何已有文件；不读 2025-07-01 以后的数据。

结果写到 `{FOLDER}/results_slippage/`。"""),
    ("code", SETUP),
    ("code", '''# 2. 实测
OUT = f"{BASE}/results_slippage"
sh(f"{PY} quantmind/research/a1min/slippage.py --orders {BASE}/v1_orders_2021_2025H1.parquet --minutes {DRIVE}/quantmind_data/A1min/parquet_tar --out {OUT}",
   log=f"{BASE}/slippage_log.txt")
print("完成。回到对话里告诉我一声，我来读结果。")'''),
]


def notebook(cells: list[tuple[str, str]]) -> dict:
    out = []
    for i, (kind, src) in enumerate(cells):
        c = {"cell_type": "markdown" if kind == "md" else "code", "id": f"c{i}", "metadata": {}, "source": src.splitlines(keepends=True)}
        out.append(c if kind == "md" else {**c, "execution_count": None, "outputs": []})
    return {"nbformat": 4, "nbformat_minor": 5, "cells": out,
            "metadata": {"kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"}, "language_info": {"name": "python"},
                         "colab": {"provenance": []}}}


def main(out: str) -> None:
    dst = Path(out)
    dst.mkdir(parents=True, exist_ok=True)
    head = subprocess.run(["git", "-C", str(REPO), "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
    with zipfile.ZipFile(dst / "code_bundle.zip", "w", zipfile.ZIP_DEFLATED) as z:
        for m in MODULES:
            z.write(REPO / m, m)
        for d in sorted({p.as_posix() for m in MODULES if m.startswith("quantmind/") for p in Path(m).parents if p.as_posix() != "."}):
            z.writestr(f"{d}/__init__.py", "")
        for name in ("T-064-prereg.md", "T-065-prereg.md"):
            z.write(REPO / "docs/work/tasks" / name, name)
        z.writestr("COMMIT.txt", head + "\n")
    for name, cells in (("T065_信息模型_训练与评估.ipynb", TRAIN), ("T064_滑点实测.ipynb", SLIP)):
        (dst / name).write_text(json.dumps(notebook(cells), ensure_ascii=False, indent=1), encoding="utf-8")
    print("\n".join(f"{p.name} {p.stat().st_size:,}" for p in sorted(dst.iterdir())))


if __name__ == "__main__":
    main(sys.argv[1])
