<#
Reads the PC it runs on for .\bench.cmd compare (scripts/windows_pc.py) and changes nothing. Windows PowerShell 5.1.
Prints one line of JSON in ASCII, so that no console code page can change a letter in it.

  powershell -NoProfile -ExecutionPolicy Bypass -File pc_state.ps1 -Read facts   # what the PC is
  powershell -NoProfile -ExecutionPolicy Bypass -File pc_state.ps1 -Read load    # what it does right now

facts: the PC's name for its model, Windows with its build, the processor, the GPUs with their drivers, the memory, the
power source, the power plan and the power mode. A value that cannot be read is null.
load: over -Windows windows of -Seconds each, the processor time every process used, as a share of all logical
processors (the largest window counts), the programs that used most of it, and the sum of the GPU engines' use. The same
two reads as run_job.ps1's gate; the reasons for them are there.
#>
param(
    [Parameter(Mandatory = $true)][ValidateSet("facts", "load")][string]$Read,
    [int]$Windows = 3,
    [double]$Seconds = 1
)

$ErrorActionPreference = "Stop"

function Get-Value([scriptblock]$Block) {
    try { return (& $Block) } catch { return $null }
}

# The maker's name for the model. A PC put together by hand has a placeholder there: its main board says more.
function Get-ModelName {
    $cs = Get-CimInstance Win32_ComputerSystem
    $name = "$($cs.Manufacturer) $($cs.Model)".Trim()
    if ($name -notmatch 'O\.E\.M|System Product Name|System manufacturer|Default string|^$') { return $name }
    $board = Get-CimInstance Win32_BaseBoard | Select-Object -First 1
    return "$($board.Manufacturer) $($board.Product)".Trim()
}

function Get-WindowsName {
    $os = Get-CimInstance Win32_OperatingSystem
    # The version stops at the build (10.0.26200); the update revision and the yearly name are in the registry only.
    $key = Get-Value { Get-ItemProperty "HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion" }
    $build = "$($os.Version)$(if ($key.UBR) { ".$($key.UBR)" })"
    return "$($os.Caption.Trim())$(if ($key.DisplayVersion) { " $($key.DisplayVersion)" }), build $build"
}

function Get-Power {
    $battery = Get-Value { Get-CimInstance Win32_Battery | Select-Object -First 1 }
    $source = "no battery"
    if ($battery) {
        $source = switch ([int]$battery.BatteryStatus) { 1 { "battery" } 4 { "battery" } 5 { "battery" } default { "plugged in" } }
    }
    # "... GUID: 381b4222-f694-41f0-9685-ff5bb260df2e  (Balanced)", in the language of Windows
    $plan = Get-Value { (& powercfg /getactivescheme) -join " " }
    $planId = $null; $planName = $null
    if ($plan -match '([0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12})\s*(?:\((.*)\))?') {
        $planId = $Matches[1].ToLower(); $planName = $Matches[2]
    }
    $value = $(if ($source -eq "battery") { "ActiveOverlayDcPowerScheme" } else { "ActiveOverlayAcPowerScheme" })
    $mode = Get-Value { (Get-ItemProperty "HKLM:\SYSTEM\CurrentControlSet\Control\Power\User\PowerSchemes").$value }
    return [ordered]@{
        source       = $source
        batteryLevel = $(if ($battery) { [int]$battery.EstimatedChargeRemaining } else { $null })
        planId       = $planId
        plan         = $planName
        modeId       = $(if ($mode) { "$mode".ToLower() } else { $null })
    }
}

function Get-Facts {
    $cpu = Get-Value { Get-CimInstance Win32_Processor }
    return [ordered]@{
        model             = Get-Value { Get-ModelName }
        os                = Get-Value { Get-WindowsName }
        cpu               = Get-Value { @($cpu)[0].Name.Trim() }
        cores             = Get-Value { if ($cpu) { [int]($cpu | Measure-Object NumberOfCores -Sum).Sum } }
        logicalProcessors = [Environment]::ProcessorCount
        gpus              = @(Get-Value { Get-CimInstance Win32_VideoController | ForEach-Object {
                    [ordered]@{ name = $_.Name; driver = $_.DriverVersion } } } | Where-Object { $_ })
        memoryBytes       = Get-Value { [int64](Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory }
        power             = Get-Value { Get-Power }
    }
}

# {process id: (name, milliseconds of processor time)}. A process of another account does not show its time.
function Get-ProcessTimes {
    $times = @{}
    foreach ($p in [Diagnostics.Process]::GetProcesses()) {
        if ($p.Id -eq 0) { continue }
        try { $times[$p.Id] = @($p.ProcessName, $p.TotalProcessorTime.TotalMilliseconds) } catch { $times[$p.Id] = $null }
    }
    return $times
}

function Get-Load {
    $busiest = 0.0
    $programs = @{}
    $clock = [Diagnostics.Stopwatch]::StartNew()
    $first = $clock.Elapsed.TotalMilliseconds
    $was = Get-ProcessTimes
    for ($n = 0; $n -lt $Windows; $n++) {
        $from = $clock.Elapsed.TotalMilliseconds
        Start-Sleep -Milliseconds ([int]($Seconds * 1000))
        $now = Get-ProcessTimes
        $used = 0.0
        foreach ($id in $now.Keys) {
            # a process that started inside the window counts from zero; one that was not readable before is left out
            if ($id -eq $PID -or $null -eq $now[$id] -or ($was.ContainsKey($id) -and $null -eq $was[$id])) { continue }
            $spent = $now[$id][1] - $(if ($was.ContainsKey($id)) { $was[$id][1] } else { 0.0 })
            if ($spent -le 0) { continue }
            $used += $spent
            $programs[$now[$id][0]] += $spent
        }
        $elapsed = $clock.Elapsed.TotalMilliseconds - $from
        $busiest = [math]::Max($busiest, 100.0 * $used / ($elapsed * [Environment]::ProcessorCount))
        $was = $now
    }
    $all = ($clock.Elapsed.TotalMilliseconds - $first) * [Environment]::ProcessorCount
    return [ordered]@{
        cpuPercent      = [math]::Round($busiest, 1)
        programs        = @($programs.GetEnumerator() | Sort-Object Value -Descending | Select-Object -First 4 |
                ForEach-Object { [ordered]@{ name = $_.Key; percent = [math]::Round(100.0 * $_.Value / $all, 1) } } |
                Where-Object { $_.percent -ge 1 })
        gpuPercent      = Get-Value {
            $engines = @(Get-CimInstance Win32_PerfFormattedData_GPUPerformanceCounters_GPUEngine)
            if ($engines.Count) { [math]::Round(($engines | Measure-Object UtilizationPercentage -Sum).Sum, 1) }
        }
        freeMemoryBytes = Get-Value { [int64](Get-CimInstance Win32_OperatingSystem).FreePhysicalMemory * 1024 }
    }
}

$json = $(if ($Read -eq "facts") { Get-Facts } else { Get-Load }) | ConvertTo-Json -Depth 5 -Compress
[Console]::Out.WriteLine([regex]::Replace($json, '[^\x00-\x7F]', { param($m) '\u{0:x4}' -f [int][char]$m.Value }))
