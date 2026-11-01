"""U13 后续：scripts/v2/statement_fields_diff.py（只读、本地比对）的单元测试——合成的文档页面片段，不联网。"""
from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("statement_fields_diff", ROOT / "scripts" / "v2" / "statement_fields_diff.py")
D = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(D)

HTML = """<html><body><h3>输入参数</h3><table><tr><th>名称</th><th>类型</th><th>必选</th><th>描述</th></tr>
<tr><td>ts_code</td><td>str</td><td>Y</td><td>股票代码</td></tr></table>
<h3>输出参数</h3><table><tr><th>名称</th><th>类型</th><th>默认显示</th><th>描述</th></tr>
<tr><td>revenue</td><td>float</td><td>Y</td><td>营业收入</td></tr>
<tr><td>int_income</td><td>float</td><td>Y</td><td>利息收入(元)</td></tr>
<tr><td>forex_gain</td><td>float</td><td>Y</td><td>加:汇兑收益</td></tr>
<tr><td>new_field_x</td><td>float</td><td>N</td><td>某个新字段</td></tr>
</table><script>var a = "<tr><td>bogus</td><td>float</td></tr>";</script></body></html>"""


def test_parse_doc_reads_output_table_only():
    doc = D.parse_doc(HTML)
    assert doc == {"revenue": "营业收入", "int_income": "利息收入(元)", "forex_gain": "加:汇兑收益", "new_field_x": "某个新字段"}


def test_parse_doc_accepts_copied_text():
    doc = D.parse_doc("名称\t类型\t默认显示\t描述\nrevenue\tfloat\tY\t营业收入\nprem_earned float Y 已赚保费\n")
    assert doc == {"revenue": "营业收入", "prem_earned": "已赚保费"}


def test_diff_reports_missing_and_renamed_fields():
    ours = {"revenue": "营业收入", "int_income": "利息收入", "forex_gain": "加:汇兑净收益", "only_ours": "表里独有"}
    d = D.diff_table(D.parse_doc(HTML), ours)
    assert d["missing_in_file"] == ["new_field_x"]
    assert d["missing_in_doc"] == ["only_ours"]
    assert d["label_diff"] == [["forex_gain", "汇兑净收益", "汇兑收益"]]       # "(元)"与前缀不算差异


def test_main_exit_codes(tmp_path):
    p = tmp_path / "income.html"
    p.write_text(HTML, encoding="utf-8")
    assert D.main(["--income", str(p), "--json", str(tmp_path / "d.json")]) == 1      # 合成页面与真实表必然有差异
    empty = tmp_path / "empty.html"
    empty.write_text("<html>nothing</html>", encoding="utf-8")
    assert D.main(["--income", str(empty)]) == 2
