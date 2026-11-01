#!/usr/bin/env python
"""只读：把人工保存的 tushare 文档页面与 quantmind/v2/assistant/statement_fields.py 的 TUSHARE_FIELDS 比对（U13 后续，Judge P6.1-U13 N4）.

本脚本**不联网**、不改任何文件，只做本地比对。抓取由人工执行：用浏览器打开下面三页，"另存为"HTML（或全选复制输出参数表存成 .txt），再把文件路径传进来：
  income       https://tushare.pro/document/2?doc_id=33
  balancesheet https://tushare.pro/document/2?doc_id=36
  cashflow     https://tushare.pro/document/2?doc_id=44

用法（仓库根目录）：
  python scripts/v2/statement_fields_diff.py --income income.html --balancesheet balancesheet.html --cashflow cashflow.html [--json diff.json]
退出码：0 = 没有差异；1 = 有差异（缺字段 / 多字段 / 中文名不同）；2 = 某个页面里一个字段都没解析出来（多半存错了页面）。

比较口径：两边的中文名都先过 statement_fields.normalize_label（去掉"加: / 减: / 其中:"前缀、括号注释如"(元)"），再比较。
文档的输入参数与通用列（ts_code、ann_date、end_date、report_type…）不参与比较。
"""
from __future__ import annotations

import argparse
import html
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from quantmind.v2.assistant.statement_fields import TUSHARE_FIELDS, normalize_label  # noqa: E402

META = {"ts_code", "ann_date", "f_ann_date", "end_date", "report_type", "comp_type", "end_type", "period", "start_date",
        "update_flag", "fields"}
_CODE = re.compile(r"[a-z][a-z0-9_]*")
_TYPES = {"str", "float", "int", "number", "date", "datetime"}


def parse_doc(text: str) -> dict[str, str]:
    """文档页面（HTML 或复制出来的文本）→ {字段名: 描述}。每一行按 名称 | 类型 | 默认显示 | 描述 解析；类型列必须是 str / float / int …。"""
    t = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", text)
    t = re.sub(r"(?i)</t[dh]>", "\t", t)
    t = re.sub(r"(?i)</tr>|<br\s*/?>|</p>|</li>", "\n", t)
    t = html.unescape(re.sub(r"<[^>]+>", "", t))
    out: dict[str, str] = {}
    for line in t.splitlines():
        cells = [c.strip() for c in (line.split("\t") if "\t" in line else line.split())]
        cells = [c for c in cells if c]
        if len(cells) < 3 or not _CODE.fullmatch(cells[0]) or cells[1].lower() not in _TYPES:
            continue
        desc = cells[-1] if len(cells) >= 4 else cells[2]
        if cells[0] not in META:
            out.setdefault(cells[0], desc)
    return out


def diff_table(doc: dict[str, str], ours: dict[str, str]) -> dict:
    lab = {k: normalize_label(v) for k, v in ours.items()}
    dlab = {k: normalize_label(v) for k, v in doc.items()}
    return {"missing_in_file": sorted(set(dlab) - set(lab)),
            "missing_in_doc": sorted(set(lab) - set(dlab)),
            "label_diff": sorted([k, lab[k], dlab[k]] for k in set(lab) & set(dlab) if lab[k] != dlab[k])}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for t in TUSHARE_FIELDS:
        ap.add_argument(f"--{t}", type=Path, help=f"人工保存的 {t} 文档页面")
    ap.add_argument("--json", type=Path, help="把差异另写成 JSON（可选）")
    a = ap.parse_args(argv)
    report, rc = {}, 0
    for t, ours in TUSHARE_FIELDS.items():
        p = getattr(a, t)
        if p is None:
            continue
        doc = parse_doc(p.read_text(encoding="utf-8", errors="replace"))
        if not doc:
            print(f"[{t}] {p}：一个字段都没解析出来（页面存错了？）")
            rc = max(rc, 2)
            continue
        d = diff_table(doc, ours)
        report[t] = {"source": str(p), "n_doc": len(doc), "n_file": len(ours), **d}
        print(f"[{t}] 文档 {len(doc)} 个字段，表里 {len(ours)} 个")
        for k in d["missing_in_file"]:
            print(f"  表里缺：{k}  {doc[k]}")
        for k in d["missing_in_doc"]:
            print(f"  文档里没有：{k}  {ours[k]}")
        for k, ours_l, doc_l in d["label_diff"]:
            print(f"  中文名不同：{k}  表「{ours_l}」 文档「{doc_l}」")
        if any(d.values()):
            rc = max(rc, 1)
    if not report and rc == 0:
        ap.error("至少给一个页面：--income / --balancesheet / --cashflow")
    if a.json:
        a.json.write_text(json.dumps(report, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return rc


if __name__ == "__main__":
    sys.exit(main())
