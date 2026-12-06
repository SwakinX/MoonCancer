param(
    [Parameter(Mandatory = $true)][string]$Version,
    [Parameter(Mandatory = $true)][string]$BuildDir
)

$ErrorActionPreference = 'Stop'

$iscc = @(
    "${env:ProgramFiles(x86)}\Inno Setup 7\ISCC.exe",
    "$env:ProgramFiles\Inno Setup 7\ISCC.exe"
) | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1
if (-not $iscc) {
    throw "未找到 Inno Setup 7 的 ISCC.exe，请先安装 Inno Setup 7。"
}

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
