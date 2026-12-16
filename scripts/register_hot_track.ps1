# 注册「热榜下撤跟踪」定时任务（Windows 计划任务，每 10 分钟一轮）
# 用法（在工作区根目录，PowerShell）：
#   powershell -ExecutionPolicy Bypass -File .\social-news-radar\scripts\register_hot_track.ps1 -ProjectRoot (Get-Location)
#   schtasks /Run /TN "HotListTrack-10min"
# 取消： schtasks /Delete /TN "HotListTrack-10min" /F
param([string]$ProjectRoot = (Get-Location).Path)

$tracker = Join-Path $ProjectRoot 'social-news-radar\scripts\track_hot_lists.py'
if (-not (Test-Path $tracker)) { throw "找不到跟踪脚本：$tracker" }

$cmd = 'cmd /c cd /d "' + $ProjectRoot + '" && python "' + $tracker + '" --once'
schtasks /Create /TN "HotListTrack-10min" /TR $cmd /SC MINUTE /MO 10 /F
if ($?) { Write-Host "已注册每 10 分钟轮询；数据写入 hot_list_tracking/，报告为 热榜下撤观察.html" }
