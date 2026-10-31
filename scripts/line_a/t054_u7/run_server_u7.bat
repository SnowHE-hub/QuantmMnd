@echo off
REM T-054 U7 (2026-10-31): D2 A1 adapter merged into Qwen3.5-2B, GGUF, llama.cpp-prism 9a9394a. Port 8093, localhost only.
REM Usage: run_server_u7.bat <gguf path> <log path>
set "CUDA_PATH=C:\Program Files\NVIDIA GPU Computing Toolkit\CUDA\v13.2"
set "PATH=%CUDA_PATH%\bin;D:\LocalLLM\downloads\cublas_extracted\nvidia\cu13\bin\x86_64;D:\LocalLLM\src\llama.cpp-prism\build\bin;%PATH%"
cd /d D:\LocalLLM\src\llama.cpp-prism\build\bin
llama-server.exe -m %1 -ngl 99 -c 32768 -np 1 --port 8093 --host 127.0.0.1 -fa on --jinja --temp 0 --repeat-penalty 1.05 --repeat-last-n 32768 --seed 0 --no-webui > %2 2>&1
