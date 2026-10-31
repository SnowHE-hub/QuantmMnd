#!/bin/bash
# U7Q8n：nf4 反量化底座 + LoRA 合并（显卡），然后转 Q8_0 GGUF（同 convert.sh 的低内存补丁与 --no-mtp）
set -uo pipefail
M=/mnt/d/LocalLLM/models/t054_u7
cd /home/lenovo/projects/qm-t035
/home/lenovo/miniforge3/envs/qm-gpu/bin/python -u /home/lenovo/c3_scratch/u7/merge_lora_nf4.py $M/merged_hf_nf4deq || exit $?
cd /home/lenovo/c3_scratch/u7
rm -f $M/t054_d2_a1_nf4deq_q8_0.gguf
/home/lenovo/miniforge3/envs/qm-gpu/bin/python -u /home/lenovo/c3_scratch/u7/conv_lowmem.py $M/merged_hf_nf4deq \
  --outtype q8_0 --outfile $M/t054_d2_a1_nf4deq_q8_0.gguf --no-mtp
rc=$?
ls -la $M
exit $rc
