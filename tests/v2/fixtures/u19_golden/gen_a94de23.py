"""生成 a94de23.json：只能在 U19 之前的 a94de23 导出树上运行（核对加载到的 llm.py、loop.py 的 sha256，对不上就拒绝）。

    git archive a94de23 | tar -x -C <old>
    cp tests/v2/fixtures/u19_golden/{scenarios.py,gen_a94de23.py} <old>/tests/v2/
    cd <old> && U19_GOLDEN_OUT=<当前树>/tests/v2/fixtures/u19_golden/a94de23.json PYTHONPATH=<old> \\
        python -m pytest tests/v2/gen_a94de23.py -p no:cacheprovider --no-cov -q

文件名不以 test_ 开头，全量测试不会收集它。
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from pathlib import Path

from quantmind.line_a.harness import llm as hl
from quantmind.line_a.harness import loop as lp

SOURCE_COMMIT = "a94de2313ec55daeae02eada2569f22c25f3323f"
LLM_SHA256 = "cf98736fb24cc0aa21b15b76075e94f147941972fd78a016fd56daa909f55bab"
LOOP_SHA256 = "2c1aee8f4f5306cc1ed4b0241326ed58a09f5b4cd1137187c6759d58584aae12"


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def test_generate(tmp_path, monkeypatch, make_ref, assistant_sources, scripted):
    assert _sha(Path(hl.__file__)) == LLM_SHA256, f"{hl.__file__} 不是 a94de23 的 llm.py，拒绝生成金标准"
    assert _sha(Path(lp.__file__)) == LOOP_SHA256, f"{lp.__file__} 不是 a94de23 的 loop.py，拒绝生成金标准"
    here = Path(__file__).resolve().parent
    spec = importlib.util.spec_from_file_location("u19_golden_scenarios", here / "scenarios.py")
    sc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sc)
    root = Path(hl.__file__).resolve().parents[3]
    outputs = sc.run_all(root, tmp_path, monkeypatch, make_ref, assistant_sources, scripted)
    doc = {"meta": {"source_commit": SOURCE_COMMIT, "llm_py_sha256": LLM_SHA256, "loop_py_sha256": LOOP_SHA256,
                    "scenarios_sha256": _sha(here / "scenarios.py"), "n_outputs": len(outputs)},
           "outputs": outputs}
    Path(os.environ["U19_GOLDEN_OUT"]).write_text(json.dumps(doc, ensure_ascii=False, indent=0, sort_keys=True) + "\n", encoding="utf-8")
