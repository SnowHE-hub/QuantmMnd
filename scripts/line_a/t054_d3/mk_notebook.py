"""Generate the T-054 D3 Colab notebook (valid nbformat 4 JSON) with the runner / manifest sha256 pinned."""
import hashlib
import json
import sys
from pathlib import Path

colab = Path(sys.argv[1])
manifest = Path(sys.argv[2])
runner_sha = hashlib.sha256((colab / "d3_cloud.py").read_bytes()).hexdigest()
req_sha = hashlib.sha256((colab / "requirements_colab.txt").read_bytes()).hexdigest()
man_sha = hashlib.sha256(manifest.read_bytes()).hexdigest()


def md(s):
    return {"cell_type": "markdown", "metadata": {}, "source": s.strip("\n").splitlines(keepends=True)}


def code(s):
    return {"cell_type": "code", "metadata": {}, "execution_count": None, "outputs": [], "source": s.strip("\n").splitlines(keepends=True)}


cells = [
    md("""
# T-054 D3：A100 上用 bf16 全精度底座重训 A1 适配器

- 运行时类型选 **A100 GPU**（菜单：代码执行程序 → 更改运行时类型）。
- 从上到下按顺序运行 6 个代码格。每一格都可以重跑；训练中断（掉线、超时）后，重新连接，**从第 1 格重新运行到第 4 格**，会从最近的断点接着训。
- 这本 notebook 只读写 Drive 上的 `quantmind_colab/t054_d3/`，不碰其它文件夹；不读任何留出集，不调用外部 API；只从 Hugging Face 下载公开底座（repo 与 revision 写死）。
- 任何一格报错就停下来，把报错内容原样发回，不要自己换版本或改代码。
"""),
    code("""
# 1. 挂载 Drive，定路径，看显卡
from google.colab import drive
drive.mount('/content/drive')
ROOT = '/content/drive/MyDrive/quantmind_colab/t054_d3'
PACK = f'{ROOT}/pack'      # train.jsonl / dev.jsonl / manifest.json（本机上传，只读）
CODE = f'{ROOT}/code'      # d3_cloud.py / requirements_colab.txt（本机上传，只读）
OUT  = f'{ROOT}/out'       # 每个臂一个文件夹：断点、适配器、合并后的权重、日志、损失曲线
HF   = '/content/hf'       # 底座缓存放本地盘，不放 Drive
import os
assert os.path.isdir(PACK) and os.path.isdir(CODE), '在 Drive 上找不到 quantmind_colab/t054_d3/pack 或 code'
os.makedirs(OUT, exist_ok=True); os.makedirs(HF, exist_ok=True)
!nvidia-smi --query-gpu=name,memory.total --format=csv
"""),
    code("""
# 2. 依赖（钉版本；装不上就停，不换版本）。如果装完提示要重启运行时：重启，然后从第 1 格重跑。
!pip install -q -r {CODE}/requirements_colab.txt
!pip install -q --no-deps flash-linear-attention==0.5.2 fla-core==0.5.2
!pip list 2>/dev/null | grep -i -E '^(torch|transformers|peft|accelerate|tokenizers|safetensors|einops|flash-linear-attention|fla-core|huggingface-hub) '
"""),
    code(f"""
# 3. 载入运行器：核对代码与题包的 sha256（与预登记的值相同才继续），记录环境
import sys, shutil, hashlib
EXPECT = {{'d3_cloud.py': '{runner_sha}',
          'requirements_colab.txt': '{req_sha}',
          'manifest.json': '{man_sha}'}}
def _sha(p): return hashlib.sha256(open(p, 'rb').read()).hexdigest()
got = {{'d3_cloud.py': _sha(f'{{CODE}}/d3_cloud.py'), 'requirements_colab.txt': _sha(f'{{CODE}}/requirements_colab.txt'),
       'manifest.json': _sha(f'{{PACK}}/manifest.json')}}
assert got == EXPECT, f'文件与预登记的 sha256 不同，停：{{got}}'
shutil.copy(f'{{CODE}}/d3_cloud.py', '/content/d3_cloud.py'); sys.path.insert(0, '/content')
import d3_cloud as dc
dc.env_report(OUT)          # 版本与钉住的不同、没有显卡，都会在这里停
man = dc.verify_pack(PACK)  # train.jsonl / dev.jsonl 的大小与 sha256
"""),
    code("""
# 4. 训练三个臂（顺序：d3a → d3b → d3c）。每个臂：分词核对 → 预检（显存与耗时）→ 训练 → 合并 → 损失曲线 → 产物清单。
#    已完成的臂会自动跳过；中断后重跑这一格就接着训。一个臂出错不影响后面的臂，最后统一列出。
ARMS_TO_RUN = ['d3a', 'd3b', 'd3c']
results = {}
for ARM in ARMS_TO_RUN:
    print('=' * 30, ARM, dc.ARMS[ARM], dc.BASES[dc.ARMS[ARM]['base']])
    try:
        results[ARM] = dc.run_arm(PACK, ARM, HF, OUT, max_hours=18)
    except BaseException as e:   # SystemExit 也接住：记下原因，继续下一个臂
        if isinstance(e, KeyboardInterrupt):
            raise
        results[ARM] = f'STOPPED: {type(e).__name__}: {e}'
    print(ARM, '->', results[ARM])
print(results)
"""),
    code("""
# 5. 状态与产物清单
dc.status(OUT)
!du -sh {OUT}/*/adapter_best {OUT}/*/merged_hf 2>/dev/null
!ls -la {OUT}/*/
"""),
    code("""
# 6. 收尾：把写入刷到 Drive 再断开（合并后的权重每个臂 4–9 GB，等这一格跑完再关页面）
drive.flush_and_unmount()
print('done')
"""),
]
nb = {"cells": cells, "metadata": {"accelerator": "GPU", "colab": {"gpuType": "A100", "machine_shape": "hm", "provenance": []},
                                   "kernelspec": {"display_name": "Python 3", "name": "python3"},
                                   "language_info": {"name": "python"}}, "nbformat": 4, "nbformat_minor": 0}
(colab / "t054_d3_colab.ipynb").write_text(json.dumps(nb, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
print(json.dumps({"runner": runner_sha, "requirements": req_sha, "manifest": man_sha,
                  "notebook": hashlib.sha256((colab / "t054_d3_colab.ipynb").read_bytes()).hexdigest()}, indent=1))
