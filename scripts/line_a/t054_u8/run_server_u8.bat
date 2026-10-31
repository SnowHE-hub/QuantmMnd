@echo off
REM T-054 U8 (2026-10-31): unsloth Qwen3.5-9B Q4_K_M (sha256 e8dd9481...), llama.cpp-prism 9a9394a. Port 8093, localhost only.
REM Same server settings as S5's llama9b.sh (-c 32768 -np 1 -ngl 99 -fa on --jinja --cache-ram 0), plus temp 0.
REM Usage: run_server_u8.bat <mtp|nomtp> <n_max> <log path>
set "CUDA_PATH=C:\Program Files\NVIDIA GPU Computing Toolkit\CUDA\v13.2"
set "PATH=%CUDA_PATH%\bin;D:\LocalLLM\downloads\cublas_extracted\nvidia\cu13\bin\x86_64;D:\LocalLLM\src\llama.cpp-prism\build\bin;%PATH%"
cd /d D:\LocalLLM\src\llama.cpp-prism\build\bin
set "M=D:\LocalLLM\models\qwen35_9b_mtp_unsloth\Qwen3.5-9B-Q4_K_M.gguf"
set "BASEARGS=-m %M% -ngl 99 -c 32768 -np 1 --port 8093 --host 127.0.0.1 -fa on --jinja --cache-ram 0 --temp 0 --seed 0 --no-webui"
if "%1"=="mtp" (
  llama-server.exe %BASEARGS% --spec-type draft-mtp --spec-draft-n-max %2 > %3 2>&1
) else (
  llama-server.exe %BASEARGS% > %3 2>&1
)
