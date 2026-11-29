param(
    [string]$InstallRoot = (Join-Path $env:LOCALAPPDATA 'Programs\VlogSync'),
    [string]$Pythonw = (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312\pythonw.exe')
)
$ErrorActionPreference = 'Stop'
$launcher = Join-Path $InstallRoot 'Launch VlogSync.cmd'
if (!(Test-Path -LiteralPath $launcher -PathType Leaf)) { throw 'Install the shared VlogSync launcher first.' }
if (!(Test-Path -LiteralPath $Pythonw -PathType Leaf)) { throw 'Locate pythonw.exe and pass its path with -Pythonw.' }
$label = 'VlogSync - Daily Vlog Automation'
$desktop = [Environment]::GetFolderPath('Desktop')
$linkPath = Join-Path $desktop 'VlogSync.lnk'
$backup = Join-Path $InstallRoot 'Rollback\Before silent shortcut'
New-Item -ItemType Directory -Path $backup -Force | Out-Null
foreach ($file in @($launcher,$linkPath)) {
    $target = Join-Path $backup (Split-Path $file -Leaf)
    if ((Test-Path -LiteralPath $file) -and !(Test-Path -LiteralPath $target)) {
        Copy-Item -LiteralPath $file -Destination $target
    }
}
foreach ($file in @('DesktopLauncher.pyw','VlogSync.ico')) {
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot $file) -Destination (Join-Path $InstallRoot $file) -Force
}
$lines = [IO.File]::ReadAllLines($launcher)
if (-not ($lines -contains 'set "VLOGSYNC_PANEL_SWITCH="')) {
    $updates = foreach ($line in $lines) {
        if ($line -match '^set "BROWSER=') { 'if not defined VLOGSYNC_SHORTCUT_MANAGED ' + $line }
        elseif ($line -match 'panel\.py.*--live') {
            'set "VLOGSYNC_PANEL_SWITCH="'
            'if defined VLOGSYNC_SHORTCUT_MANAGED set "VLOGSYNC_PANEL_SWITCH=--no-browser"'
            $line + ' %VLOGSYNC_PANEL_SWITCH%'
        }
        elseif ($line -eq 'if errorlevel 1 pause') { 'if not defined VLOGSYNC_SHORTCUT_MANAGED if errorlevel 1 pause' }
        else { $line }
    }
    $updates | Set-Content -LiteralPath $launcher -Encoding ascii
}
$ws = New-Object -ComObject WScript.Shell
$link = $ws.CreateShortcut($linkPath)
$link.TargetPath = $Pythonw
$link.Arguments = '-B "' + (Join-Path $InstallRoot 'DesktopLauncher.pyw') + '"'
$link.WorkingDirectory = $InstallRoot
$link.WindowStyle = 1
$link.IconLocation = (Join-Path $InstallRoot 'VlogSync.ico') + ',0'
$link.Description = $label
$link.Save()
