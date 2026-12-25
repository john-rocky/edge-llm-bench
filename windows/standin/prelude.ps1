# The stand-in PC, inside PowerShell 7 on Linux: runs a script (-File) or a command's text (-Text) with what only Windows
# has replaced by files under $env:STANDIN (windows/standin/standin.py says which). Not for a real host.
$what, $path, $rest = $args

function global:Scene([string]$Name, $Default) {
    $file = Join-Path $env:STANDIN "scene/$Name"
    if (-not (Test-Path -LiteralPath $file)) { return $Default }
    try { $text = [IO.File]::ReadAllText($file).Trim() } catch { return $Default }      # a test took it away just now
    return $(if ($text) { $text } else { "1" })     # an empty file says yes
}

function global:Start-Sleep([double]$Seconds, [double]$Milliseconds) {
    [Threading.Thread]::Sleep([int](($Seconds * 1000 + $Milliseconds) * [double](Scene "sleep" 0.02)))
}

function global:Start-Process([string]$FilePath, [string]$ArgumentList, [string]$WorkingDirectory, [string]$WindowStyle, [switch]$PassThru,
        [string]$RedirectStandardOutput, [string]$RedirectStandardError) {
    if ($FilePath -like "*curl.exe") {
        return Microsoft.PowerShell.Management\Start-Process -FilePath "$env:STANDIN/Windows/System32/curl.exe" -ArgumentList $ArgumentList -PassThru `
            -RedirectStandardOutput $RedirectStandardOutput -RedirectStandardError $RedirectStandardError
    }
    if ($FilePath -like "*cmd.exe") {
        # /d /s /c "<command line>": the same line in bash, the engine its child
        $line = $ArgumentList.Substring($ArgumentList.IndexOf("/c `"") + 4)
        & chmod -R +x (Split-Path ($line -split '"')[1])   # Windows has no such bit, and a zip carries none
        $sh = [IO.Path]::GetTempFileName()
        [IO.File]::WriteAllText($sh, $line.Substring(0, $line.Length - 1).Replace("< NUL", "< /dev/null") + "`nexit `$?`n")
        # the log it writes stands in its command line, as on Windows
        return Microsoft.PowerShell.Management\Start-Process -FilePath "/bin/bash" -ArgumentList "$sh $([regex]::Match($line, '> "([^"]+)"').Groups[1].Value)" -PassThru
    }
    return Microsoft.PowerShell.Management\Start-Process -FilePath (Join-Path $env:STANDIN "bin/powershell.exe") -ArgumentList $ArgumentList -PassThru
}

function global:Invoke-CimMethod([string]$ClassName, [string]$MethodName, $Arguments) {
    $sh = [IO.Path]::GetTempFileName()
    $words = ($Arguments.CommandLine -split " ", 2)[1]
    [IO.File]::WriteAllText($sh, "cd /; exec setsid `"$env:STANDIN/bin/powershell.exe`" $words < /dev/null >> `"$env:STANDIN/detached.out`" 2>&1`n")
    $null = Microsoft.PowerShell.Management\Start-Process -FilePath "/usr/bin/setsid" -ArgumentList "-f /bin/bash $sh"
    return [pscustomobject]@{ ReturnValue = 0; ProcessId = 1 }
}

function global:Get-CimInstance([string]$ClassName, [string]$Filter, $ErrorAction) {
    switch -Wildcard ($ClassName) {
        "Win32_PerfFormattedData_GPUPerformanceCounters_GPUEngine" {
            # "31 WorkloadsSessionHost": the NPU's use, and whose; a run's own engine is never among them here
            $npu = (Scene "npu" "0") -split " "
            [pscustomobject]@{ Name = "pid_${PID}_luid_0x0_0x1_phys_0_eng_0_engtype_Compute"; UtilizationPercentage = [double]$npu[0] }
        }
        "Win32_Process" {
            if ($Filter -match "ParentProcessId=(\d+)") {
                # the engine under its shell: read where it costs nothing, since an engine here lives for a moment
                $children = "/proc/$($Matches[1])/task/$($Matches[1])/children"
                foreach ($id in @(try { ([IO.File]::ReadAllText($children)).Trim() -split " " } catch { }) | Where-Object { $_ }) {
                    $line = try { [IO.File]::ReadAllText("/proc/$id/cmdline").Replace([char]0, [char]32) } catch { "" }
                    [pscustomobject]@{ ProcessId = [int]$id; CommandLine = $line; Name = [regex]::Match($line, "([^/ ]+\.exe)( |$)").Groups[1].Value }
                }
                return
            }
            if ($Filter -like "*vmmem*") { if (Scene "wsl-machine" "") { [pscustomobject]@{ ProcessId = 1; Name = "vmmemWSL" } }; return }
            # another stand-in on this Linux host has its own processes
            & ps -ww -eo pid=,args= | Where-Object { $_.Contains($env:STANDIN) } | ForEach-Object {
                $id, $line = $_.Trim() -split "\s+", 2
                [pscustomobject]@{ ProcessId = [int]$id; CommandLine = $line }
            }
        }
        "Win32_OperatingSystem" { [pscustomobject]@{ Caption = "Microsoft Windows 11 Home"; Version = "10.0.26200"; FreePhysicalMemory = 1MB * [double](Scene "free-gib" 24); FreeVirtualMemory = 1MB * [double](Scene "free-commit-gib" 30) } }
        "Win32_ComputerSystem" { [pscustomobject]@{ Model = "Stand-in"; Manufacturer = "Stand-in"; TotalPhysicalMemory = 34359738368 } }
        "Win32_Processor" { [pscustomobject]@{ Name = "Stand-in CPU" } }
        "Win32_VideoController" { [pscustomobject]@{ Name = "NVIDIA GeForce RTX 5080 Laptop GPU"; DriverVersion = "1"; AdapterRAM = 1 } }
        "Win32_Battery" { [pscustomobject]@{ BatteryStatus = 2; EstimatedChargeRemaining = 96 } }
        default { }
    }
}

# every connection the fake ssh and scp make is a line in ssh.log, as in sshd's own log
function global:Get-WinEvent([string]$ListLog, [string]$LogName, [switch]$Oldest, [int]$MaxEvents, $FilterHashtable, $ErrorAction) {
    if ($ListLog) { return [pscustomobject]@{ IsEnabled = $true } }
    if ($Oldest) { return [pscustomobject]@{ TimeCreated = (Get-Date).AddDays(-1) } }
    $log = Join-Path $env:STANDIN "ssh.log"
    $found = @(@(if (Test-Path $log) { Get-Content $log }) | ForEach-Object { [datetime]::Parse($_) } |
            Where-Object { $_ -ge $FilterHashtable.StartTime -and $_ -le $FilterHashtable.EndTime })
    if (-not $found.Count) { Write-Error -Message "none" -ErrorId "NoMatchingEventsFound" -ErrorAction Stop }
    $found | ForEach-Object { [pscustomobject]@{ TimeCreated = $_; Message = "sshd: Accepted publickey for u from 192.0.2.1 port 1 ssh2" } }
}

$env:PATH = "$env:STANDIN/bin:$env:PATH"
$env:SystemRoot = Join-Path $env:STANDIN "Windows"
if ($what -eq "-File") {
    $words = foreach ($w in $rest) { if ($w -match "^-[A-Za-z]+$") { $w } else { "'" + "$w".Replace("'", "''") + "'" } }
    Invoke-Expression "& '$path' $($words -join ' ')"
} else {
    # .NET calls in a command take no backslash here: the paths under the stand-in lose theirs
    $text = [IO.File]::ReadAllText($path)
    $text = [regex]::Replace($text, [regex]::Escape($env:STANDIN) + "[^'`"\s;]*", { param($m) $m.Value.Replace("\", "/") })
    Invoke-Expression $text
}
