"""C15 实验页：judge/experiments.json（ex-1）。设计见 docs/v2/prereg/C15_experiments_page.md；合同见 D1 事后改动 32。

全部是临时目录里造的假预登记目录（编号 X1、U16 等，内容是编的）。不读仓库里真实的预登记和结果文件。
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest
from test_mobile_export import _touched, doc, export, make_world

from quantmind.v2.mobile_export import build

CANARY = ["金丝雀", "CANARYBODY", "0.4271", "987654.32"]
_opened: list = []


def _hook(ev, args):
    if ev == "open" and args and isinstance(args[0], (str, bytes, os.PathLike)):
        p = os.fsdecode(args[0])
        if p.endswith(".md"):
            _opened.append(p)


sys.addaudithook(_hook)


class _Ctx:
    """experiments_doc 只用 ctx.env、ctx.e、ctx.export_errors"""
    e = "2026-12-11"

    def __init__(self):
        self.export_errors = []

    def env(self, status, source, *, as_of=None, data=None, reason=None, **kw):
        return {"status": status, "source": source, "as_of": as_of, "reason": reason, "data": data}


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    _touched.clear()
    _opened.clear()
    yield
    assert _touched == []


@pytest.fixture
def pre(tmp_path, monkeypatch):
    d = tmp_path / "prereg"
    d.mkdir()
    monkeypatch.setattr(build, "PREREG_DIR", d)
    return d


def put(d: Path, name: str, text: str) -> Path:
    p = d / name
    p.write_text(text, encoding="utf-8")
    return p


def prereg(title="示例实验", head=("- 登记时间：2026-11-01。",), body=("## 1. 问题", "问题的正文。", "## 2. 判定规则", "合格线写在这里。")) -> str:
    return "\n".join([f"# X 预登记：{title}", "", *head, "", *body, ""])


def results(head=("**结论：达标**",), body=("## 1. 样本", "样本正文 CANARYBODY 0.4271 金丝雀", "## 2. 判定", "判定正文")) -> str:
    return "\n".join(["# X 结果：示例", "", *head, "", *body, ""])


def run() -> dict:
    out = build.experiments_doc(_Ctx())
    assert out["status"] == "ok"
    return out["data"]


def entry(data: dict, key: str) -> dict:
    return next(r for r in data["experiments"] if r["key"] == key)


def dumped(x) -> str:
    return json.dumps(x, ensure_ascii=False)


# ---------------------------------------------------------------------------- 1 字段
def test_1_fields_from_header_and_titles(pre):
    put(pre, "X1_full.md", prereg(head=("- 登记时间：2026-11-02。提交号：`abc1234`", "- 本文件在写任何代码之前单独提交。", "- 偏离：无"),
                                  body=("## 1. 问题", "问" * 500 + " CANARYBODY 金丝雀", "### 1.1 细节", "细节正文 TypeError /home/x/y.py", "## 2. 判定规则", "合格线")))
    put(pre, "X1_full_results.md", results())
    d = run()
    r = entry(d, "X1_full")
    assert d["format"] == "ex-1" and d["statuses"] == ["进行中", "达标", "未达标", "未检测到", "未揭盲", "已偏离"]
    assert (r["id"], r["title"], r["registered"], r["commit"], r["prereg_before_code"]) == ("X1", "示例实验", "2026-11-02", "abc1234", True)
    assert (r["status"], r["status_note"], r["conclusion"], r["result"], r["result_note"], r["deviated"]) == ("达标", None, "达标", "visible", None, False)
    assert [(s["key"], s["level"], s["title"]) for s in r["prereg_sections"]] == [("1", 2, "问题"), ("1.1", 3, "细节"), ("2", 2, "判定规则")]
    assert all(s["excerpt"] is None for s in r["prereg_sections"])                         # 事后改动 1：正文不读进导出
    assert not any(c in dumped(d) for c in CANARY + ["TypeError", "/home/", "问问"])
    assert [(s["key"], s["title"]) for s in r["result_sections"]] == [("1", "样本"), ("2", "判定")]
    assert all(set(s) == {"key", "level", "title"} for s in r["result_sections"])          # 结果一边没有摘录


def test_1b_missing_header_fields_are_null(pre):
    put(pre, "X2_bare.md", "# 没有冒号的标题\n\n## 一节\n正文\n")
    r = entry(run(), "X2_bare")
    assert (r["title"], r["registered"], r["commit"], r["prereg_before_code"], r["deviated"]) == ("没有冒号的标题", None, None, None, None)
    assert r["prereg_sections"] == [{"key": None, "level": 2, "title": "一节", "excerpt": None}]


# ---------------------------------------------------------------------------- 2 状态表
@pytest.mark.parametrize("line,status,note", [
    ("**结论：达标**", "达标", None),
    ("- 判定：不达标", "未达标", None),
    ("**预登记结论：E 不通过**", "未达标", None),
    ("结论：未检测到正向差异", "未检测到", None),
    ("状态：已偏离预登记", "已偏离", None),
    ("状态：进行中", "进行中", None),
    ("结论：看情况", "进行中", "状态未解析"),
    ("没有结论行", "进行中", "状态未解析"),
])
def test_2_status_parsing(pre, line, status, note):
    put(pre, "X3_s.md", prereg())
    put(pre, "X3_s_results.md", results(head=(line,)))
    d = run()
    r = entry(d, "X3_s")
    assert (r["status"], r["status_note"], r["result"]) == (status, note, "visible")
    assert d["counts"][status] == 1 and sum(d["counts"].values()) == 1 and d["unparsed"] == (1 if note else 0)
    if status == "已偏离":
        assert r["deviated"] is True


def test_2b_conclusion_from_a_heading_and_no_results_file(pre):
    put(pre, "X4_h.md", prereg())
    put(pre, "X4_h_results.md", results(head=(), body=("## 1. 判定：未达标", "正文")))
    put(pre, "X5_none.md", prereg())
    d = run()
    assert entry(d, "X4_h")["status"] == "未达标"
    n = entry(d, "X5_none")
    assert (n["status"], n["status_note"], n["result"], n["result_note"], n["result_sections"]) == ("进行中", None, "none", "尚无结果", [])
    assert d["counts"] == {"进行中": 1, "达标": 0, "未达标": 1, "未检测到": 0, "未揭盲": 0, "已偏离": 0}


def test_2c_body_lines_never_count_as_header(pre):
    """正文里的“结论：”“偏离：”“未揭盲”“日期：”都不算：只认文件头和标题。"""
    put(pre, "X16_body.md", prereg(head=(), body=("## 1. 问题", "- 日期：2026-01-01", "偏离：有", "本节提到未揭盲的做法")))
    put(pre, "X16_body_results.md", results(head=(), body=("## 1. 样本", "**结论：达标**", "偏离：有")))
    r = entry(run(), "X16_body")
    assert (r["status"], r["status_note"], r["conclusion"], r["deviated"], r["registered"], r["result"]) == ("进行中", "状态未解析", None, None, None, "visible")


# ---------------------------------------------------------------------------- 3、4 U16 和未揭盲
def test_3_u16_results_are_never_opened(pre):
    put(pre, "U16_secret.md", prereg(title="示例 U16"))
    rp = put(pre, "U16_secret_results.md", results(head=("**结论：达标** 金丝雀",), body=("## 1. 金丝雀 0.4271", "CANARYBODY")))
    _opened.clear()
    d = run()
    r = entry(d, "U16_secret")
    assert (r["status"], r["result"], r["result_note"], r["result_sections"], r["conclusion"]) == ("未揭盲", "blinded", "未揭盲，结果不可见", [], None)
    assert str(rp) not in _opened and not any(p.endswith("U16_secret_results.md") for p in _opened)
    assert not any(c in dumped(d) for c in CANARY)


def test_4_self_declared_blinded_prereg_does_not_open_results(pre):
    put(pre, "X6_b.md", prereg(head=("- 登记时间：2026-11-03。本实验未揭盲。",)))
    rp = put(pre, "X6_b_results.md", results())
    _opened.clear()
    r = entry(run(), "X6_b")
    assert any(p.endswith("X6_b.md") for p in _opened)          # 钩子确实看得见读预登记
    assert (r["status"], r["result"], r["result_note"], r["result_sections"]) == ("未揭盲", "blinded", "未揭盲，结果不可见", [])
    assert str(rp) not in _opened


# ---------------------------------------------------------------------------- 5、6 结果的正文和数字不出去
def test_5_results_body_never_flows_out_and_title_digits_are_masked(pre):
    put(pre, "X7_r.md", prereg())
    put(pre, "X7_r_results.md", results(body=("## 1. 误拒（12 条）", "CANARYBODY 0.4271 金丝雀", "### 4.1 第 2 轮 种子 20261033", "金丝雀",
                                              "```", "# 代码块里的井号 CANARYBODY", "```", "#### 四级标题 金丝雀")))
    d = run()
    r = entry(d, "X7_r")
    assert [(s["key"], s["title"]) for s in r["result_sections"]] == [("1", "误拒（# 条）"), ("4.1", "第 # 轮 种子 #")]
    assert not any(c in dumped(d) for c in CANARY)


def test_6_conclusion_with_digits_is_not_exported(pre):
    put(pre, "X8_c.md", prereg())
    put(pre, "X8_c_results.md", results(head=("**结论：达标，误拒 6.56%**",)))
    r = entry(run(), "X8_c")
    assert (r["status"], r["conclusion"], r["conclusion_note"]) == ("达标", None, "结论行里有数字，这一版只给状态")


# ---------------------------------------------------------------------------- 7 事后改动
def test_7_amendments_count_titles_only(pre):
    body = ("## 1. 问题", "正文", "## 事后改动", "### 追加：第一轮", "第一轮正文 SECRETAMEND", "### 2026-11-06 追加", "正文", "### 追加：第三轮", "正文",
            "## 事后改动 7：改了门槛", "正文 SECRETAMEND", "### 7.1 细节", "正文", "## 事后改动 8：又改", "正文", "## 12. 预登记修订：族", "正文 SECRETAMEND")
    put(pre, "X9_a.md", prereg(body=body))
    r = entry(run(), "X9_a")
    assert r["amendments"] == 6
    assert "SECRETAMEND" not in dumped(r) and "细节" in [s["title"] for s in r["prereg_sections"]]


# ---------------------------------------------------------------------------- 8 隐私
def test_8_privacy_blocks_only_the_field(pre):
    put(pre, "X10_p.md", prereg(body=("## 1. 本金 987654.32 元", "正文", "## 2. 规则", "持仓市值 987654.32 元")))
    out = build.experiments_doc(_Ctx())
    r = entry(out["data"], "X10_p")
    assert r["prereg_sections"][0]["title"] == "（这一节的标题没过隐私检查，不导出）" and r["prereg_sections"][1]["excerpt"] is None
    assert "987654" not in dumped(out)
    from quantmind.v2.mobile_export.core import gate
    assert gate({"data": out["data"]})[1] is None


# ---------------------------------------------------------------------------- 9 缺失、跳过、排序
def test_9_missing_dir_skips_and_order(pre, tmp_path, monkeypatch):
    put(pre, "X11_late.md", prereg(head=("- 日期：2026-11-09",)))
    put(pre, "X12_early.md", prereg(head=("- 登记日期：2026-10-01",)))
    put(pre, "X13_nodate.md", prereg(head=()))
    put(pre, "坏 名字.md", prereg())
    put(pre, "X14_constants.json", "{}")
    put(pre, "X15_orphan_results.md", results())
    d = run()
    assert [r["key"] for r in d["experiments"]] == ["X12_early", "X11_late", "X13_nodate"]
    assert d["unreadable"] == 1
    monkeypatch.setattr(build, "PREREG_DIR", tmp_path / "nope")
    m = build.experiments_doc(_Ctx())
    assert (m["status"], m["reason"], m["data"]) == ("missing", "读不到预登记目录", None)


# ---------------------------------------------------------------------------- 10 接入
def test_10_build_trees_writes_judge_experiments(tmp_path, monkeypatch):
    d = tmp_path / "prereg"
    d.mkdir()
    put(d, "X1_full.md", prereg())
    put(d, "X1_full_results.md", results())
    monkeypatch.setattr(build, "PREREG_DIR", d)
    w = make_world(tmp_path)
    export(w)
    x = doc(w, "judge/experiments.json")
    assert x["status"] == "ok" and x["data"]["format"] == "ex-1" and [r["status"] for r in x["data"]["experiments"]] == ["达标"]
    assert "CANARYBODY" not in json.dumps(x)


def test_11_judge_p3_8_and_j15_2_boundaries(pre):
    """Judge P3-8 与 P3-11 (J15-2)：H1 未揭盲、无二三级标题结果文件截断、最早冒号切分、全角数字脱敏。"""
    # 1) H1 含“未揭盲”且正文无“未揭盲”时仍判未揭盲、绝不打开结果文件
    put(pre, "X20_h1blind.md", "# X20：某实验（未揭盲）\n- 日期：2026-11-01\n## 1. 目标\n正文\n")
    put(pre, "X20_h1blind_results.md", "# 结果\n结论：达标\n")
    # 2) 多冒号 H1 按最早出现的冒号切分（半角 : 在全角 ： 之前）
    put(pre, "X21_colon.md", "# X21: 实验主标题（注：副说明）\n- 日期：2026-11-02\n## 1. 目标\n")
    # 3) 全角数字在结果标题和结论行中必须脱敏（杀掉 J15-2）
    put(pre, "X22_fw.md", "# X22：全角数字测试\n- 日期：2026-11-03\n## 1. 目标\n")
    put(pre, "X22_fw_results.md", "# X22 结果\n结论：达标，样本１２３条\n## 1. 收益１２.５％\n正文\n")
    # 4) 无 ##/### 的结果文件超过 30 行的正文不进 rhead
    put(pre, "X23_nohead.md", "# X23：无二级标题结果\n- 日期：2026-11-04\n## 1. 目标\n")
    body_lines = ["# X23 结果"] + [f"说明行 {i}" for i in range(40)] + ["结论：达标"]
    put(pre, "X23_nohead_results.md", "\n".join(body_lines) + "\n")

    d = run()
    r20 = entry(d, "X20_h1blind")
    assert r20["result"] == "blinded" and r20["status"] == "未揭盲" and r20["conclusion"] is None
    r21 = entry(d, "X21_colon")
    assert r21["title"] == "实验主标题（注：副说明）"
    r22 = entry(d, "X22_fw")
    assert r22["status"] == "达标" and r22["conclusion"] is None and r22["conclusion_note"] == build.EX_CONCLUSION_DIGITS
    assert r22["result_sections"][0]["title"] == "收益#.#％"
    r23 = entry(d, "X23_nohead")
    assert r23["status"] == "进行中" and r23["status_note"] == build.EX_UNPARSED
