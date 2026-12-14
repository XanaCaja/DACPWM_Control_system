# 生成独立免安装文件夹，不包含实验数据、缓存或开发环境。
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$buildStamp = Get-Date -Format 'yyyyMMdd_HHmmss'
$projectRoot = Split-Path -Parent $PSScriptRoot
$releaseRoot = Join-Path $projectRoot "release\$buildStamp"
$buildRoot = Join-Path $projectRoot "union_build\portable_$buildStamp"
$python = Join-Path $projectRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) { $python = Join-Path (Split-Path -Parent $projectRoot) '.venv\Scripts\python.exe' }
$previousPythonPath = $env:PYTHONPATH
$env:PYTHONPATH = (Join-Path $PSScriptRoot 'build_support') + [IO.Path]::PathSeparator + $previousPythonPath
try {
& $python -m PyInstaller --name SerialHost --onedir --windowed --distpath $releaseRoot --workpath $buildRoot --specpath $buildRoot --exclude-module PySide6.QtWebEngineCore --exclude-module PySide6.QtWebEngineWidgets --exclude-module PySide6.QtWebEngineQuick --exclude-module PySide6.QtQml --exclude-module PySide6.QtQuick --exclude-module PySide6.QtPdf --exclude-module PySide6.QtPdfWidgets --exclude-module tkinter --exclude-module matplotlib --exclude-module IPython --hidden-import serial.tools.list_ports_windows --hidden-import serial.urlhandler.protocol_loop main.py
if ($LASTEXITCODE -ne 0) { throw '打包失败，请检查输出日志。' }
} finally {
    $env:PYTHONPATH = $previousPythonPath
}
$portableFolder = Join-Path $releaseRoot 'SerialHost'
Copy-Item -LiteralPath (Join-Path $projectRoot 'config.json') -Destination (Join-Path $portableFolder 'config.json')
Copy-Item -LiteralPath '.\Portable_Readme.txt' -Destination (Join-Path $portableFolder '使用说明.txt')
Write-Output "免安装目录：$portableFolder"
