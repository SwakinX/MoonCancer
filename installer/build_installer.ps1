param(
    [Parameter(Mandatory = $true)][string]$Version,
    [Parameter(Mandatory = $true)][string]$BuildDir
)

$ErrorActionPreference = 'Stop'

# ISCC 探测：优先读卸载注册表（winget 可能装到用户目录），再回退常见安装路径
function Find-Iscc {
    $registryRoots = @(
        'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall',
        'HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall',
        'HKCU:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall'
    )
    $installDirs = @()
    foreach ($root in $registryRoots) {
        Get-ChildItem $root -ErrorAction SilentlyContinue | ForEach-Object {
            $entry = Get-ItemProperty $_.PSPath -ErrorAction SilentlyContinue
            if ($entry.DisplayName -like 'Inno Setup 7*' -and $entry.InstallLocation) {
                $installDirs += $entry.InstallLocation
            }
        }
    }
    $installDirs += @(
        "$env:ProgramFiles\Inno Setup 7",
        "${env:ProgramFiles(x86)}\Inno Setup 7",
        "$env:LOCALAPPDATA\Programs\Inno Setup 7"
    )
    foreach ($dir in $installDirs) {
        $candidate = Join-Path $dir 'ISCC.exe'
        if (Test-Path $candidate) { return $candidate }
    }
    return $null
}

$iscc = Find-Iscc
if (-not $iscc) {
    throw "未找到 Inno Setup 7 的 ISCC.exe（已检查注册表 HKLM/HKCU、Program Files、LOCALAPPDATA\Programs），请先安装 Inno Setup 7。"
}
# 仅用于日志：不能用 Write-Output，否则会被调用方当成返回路径的一部分
Write-Host "ISCC: $iscc"

$outputDir = Join-Path $BuildDir 'installer'
New-Item -ItemType Directory -Path $outputDir -Force | Out-Null

& $iscc "/DMyAppVersion=$Version" "/DMyBuildDir=$BuildDir" "/DMyOutputDir=$outputDir" (Join-Path $PSScriptRoot 'MoonCancer.iss') | Out-Host
if ($LASTEXITCODE -ne 0) {
    throw "Inno Setup 编译失败，退出码 $LASTEXITCODE"
}

$setupPath = Join-Path $outputDir "MoonCancer_x64_v${Version}_Setup.exe"
if (-not (Test-Path $setupPath)) {
    throw "安装包未生成: $setupPath"
}

Write-Output $setupPath
