# 启动文档问答智能体
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

Write-Host "== 环境 ==" -ForegroundColor Cyan
python -c "import sys; print('Python', sys.version.split()[0])"

if (-not (Test-Path ".env")) {
    Write-Host "缺少 .env，请复制 .env.example 并填入 DEEPSEEK_API_KEY" -ForegroundColor Yellow
    exit 1
}

Write-Host "== 启动 ==" -ForegroundColor Cyan
Write-Host "浏览器打开 http://127.0.0.1:8010" -ForegroundColor Green
python app/server.py
