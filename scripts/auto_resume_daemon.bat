@echo off
chcp 65001 >nul
title QuantMind V2 断点续跑守护
rem 在 WSL 里运行续跑守护进程：额度用完时等待重置，恢复后自动起新的 Claude CLI 会话，读状态机继续推进。
rem 无人值守时的权限参数在 WSL 的 /home/lenovo/projects/qmv2-integration/state/daemon.env 里设置（CLAUDE_PERMISSION_ARGS），默认不放开。
rem 用法：双击运行；关闭这个窗口即停止守护。查看状态：auto_resume_daemon.bat --status
wsl.exe -d Ubuntu -- bash -lc "bash /home/lenovo/projects/qmv2-integration/scripts/auto_resume_daemon.sh %*"
pause
