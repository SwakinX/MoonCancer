# 创建一个详细的CPU信息报告
$cpuInfo = Get-CimInstance -ClassName Win32_Processor
$systemInfo = Get-CimInstance -ClassName Win32_ComputerSystem
$osInfo = Get-CimInstance -ClassName Win32_OperatingSystem

# 输出CPU基本信息
Write-Host "=== CPU基本信息 ===" -ForegroundColor Green
Write-Host "CPU名称: $($cpuInfo.Name)"
Write-Host "制造商: $($cpuInfo.Manufacturer)"
Write-Host "物理核心数: $($cpuInfo.NumberOfCores)"
Write-Host "逻辑处理器数: $($cpuInfo.NumberOfLogicalProcessors)"
Write-Host "当前时钟速度: $($cpuInfo.CurrentClockSpeed) MHz"
Write-Host "最大时钟速度: $($cpuInfo.MaxClockSpeed) MHz"
Write-Host "L2缓存大小: $($cpuInfo.L2CacheSize) KB"
Write-Host "L3缓存大小: $($cpuInfo.L3CacheSize) KB"
Write-Host "架构: $($cpuInfo.Architecture)"
Write-Host "处理器ID: $($cpuInfo.ProcessorId)"
Write-Host "版本: $($cpuInfo.Version)"
Write-Host "状态: $($cpuInfo.Status)"

# 输出当前CPU使用率
$cpuUsage = Get-Counter '\Processor(_Total)\% Processor Time' | Select-Object -ExpandProperty CounterSamples | Select-Object -ExpandProperty CookedValue
Write-Host "`n=== CPU当前使用率 ===" -ForegroundColor Green
Write-Host "CPU使用率: $([Math]::Round($cpuUsage, 2))%"

# 输出系统内存信息
$totalMemory = [Math]::Round($systemInfo.TotalPhysicalMemory / 1GB, 2)
$freeMemory = [Math]::Round($osInfo.FreePhysicalMemory / 1MB, 2)
$usedMemory = $totalMemory - $freeMemory
$memoryUsage = [Math]::Round(($usedMemory / $totalMemory) * 100, 2)

Write-Host "`n=== 系统内存信息 ===" -ForegroundColor Green
Write-Host "总内存: $totalMemory GB"
Write-Host "已用内存: $usedMemory GB"
Write-Host "可用内存: $freeMemory GB"
Write-Host "内存使用率: $memoryUsage%"
exit 0
