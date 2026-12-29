param(
    [switch]$Remove
)

$ErrorActionPreference = "Stop"
$startupDir = [Environment]::GetFolderPath("Startup")
$shortcutPath = Join-Path $startupDir "Antigravity Quota Reminder.lnk"
$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$pythonw = Join-Path $scriptDir ".venv\Scripts\pythonw.exe"
$appScript = Join-Path $scriptDir "tray_app.py"

if ($Remove) {
    if (Test-Path $shortcutPath) {
        Remove-Item $shortcutPath -Force
        Write-Host "已移除开机自启快捷方式: $shortcutPath"
    } else {
        Write-Host "未找到开机自启快捷方式，无需移除。"
    }
    exit 0
}

if (-not (Test-Path $pythonw)) {
    throw "未找到虚拟环境 $pythonw，请先创建 .venv。"
}

$wsh = New-Object -ComObject WScript.Shell
$shortcut = $wsh.CreateShortcut($shortcutPath)
$shortcut.TargetPath = $pythonw
$shortcut.Arguments = "`"$appScript`""
$shortcut.WorkingDirectory = $scriptDir
$shortcut.Description = "Antigravity 本地额度使用提醒"
$shortcut.Save()

Write-Host "已添加开机自启快捷方式: $shortcutPath"
