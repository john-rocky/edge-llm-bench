<#
Runs one job on this Windows host: the job.json scripts/run_windows_matrix.py plans
(launches = tool + args + runs), every run one fresh engine process with stdout and stderr in one
file, the host facts and the sha256 of every engine file in host.json. Windows PowerShell 5.1.

  powershell -NoProfile -ExecutionPolicy Bypass -File run_job.ps1 -JobDir <dir> -LogDir <dir>
      -ModelDir <dir> -EngineDir <dir> [-BusyFile <file> -BusyLabel <text>] [-DeviceModel <text>]
      [-LitertDirName <dir under EngineDir>] [-PurgeEngineCaches] [-QuietCpuPercent N] [-QuietGpuMiB N]
      [-QuietGpuEnginePercent N] [-QuietWaitMinutes N] [-GpuSampleSeconds N] [-AfterGpuReadSeconds N]
      [-EngineQos on|off|alt] [-BetweenRunsSeconds N] [-AfterLongGpuSeconds N] [-StopAt <UTC time, yyyy-MM-ddTHH:mm:ssZ>]
      [-Undisturbed [-Repeats N] [-WindowsWaitMinutes N]]

EngineDir holds the tools by name: litert\litert_lm_advanced_main_windows.exe and its DLLs (another build of it
in the dir -LitertDirName names), llama-cpu\llama-cli.exe, llama-gpu\llama-cli.exe (Vulkan),
llama-cuda\llama-cli.exe (CUDA, with the CUDA runtime DLLs beside it) (scripts/windows_ssh_executor.py stages them).
A launch's exe names another program of its llama.cpp dir: a native-benchmark row runs llama-bench.exe, and each of its
runs is two launches, one entry each (<row>-<k>-prefill, <row>-<k>-decode). A text row runs llama-server.exe: with passes N
and request <file under JobDir> the job waits until the server listens, sends the request N times with Windows' curl.exe, one
after the other, and ends the server when the answers are in. Its exit code is then the end the job gave it; the run's log
says how it went (===TWO_PASS ...===, the answers, the server's own log) and the JSON's server says it again (why, seconds).
A tool named <tool>@<tag> is another release of it, in a dir of that name (EngineDir\llama-cpu@b13400; LiteRT-LM's in
litert-<tag>), and a launch's firstRun is the number of its first run: a list that runs two releases in turn names each
run's launch apart. A model with a link is that file again under a folder of the other release (ModelDir\@<tag>, a hard
link), where its caches stay apart; the folder goes at the job's end.
A run already on disk (<id>_run<k>.json) is kept and skipped, so a stopped job can be started again.
With -StopAt the job starts no run at or after that time: it ends there, job.done says FAILED with the first run that
did not start, and the finished runs stay. A run already going at that time goes on to its end.
-PurgeEngineCaches clears the local LiteRT-LM build's caches beside its models and the package's CPU weights
in this job. The job drops the private weights on exit. Each package launch records the files before and after it.
Before each run the job waits (at most QuietWaitMinutes) until the host is quiet: the CPU every process used (Get-CpuBusyPercent) under QuietCpuPercent in each of three one-second windows
in a row, and NVIDIA memory in use under QuietGpuMiB; a run that starts past the wait says so in its JSON
(before.quietGate = timeout) with the load it saw. The _Total "% Processor Time" counter, the gate's reading in the
earlier job, is not in the gate: under MSI Center's Extreme Performance it has read well above the processes' load (26,
20 and 13 % against about 2 %, 2026-11-09 22:38). The job reads it and "% Idle Time" once before each run, for the
record only (before.processorTimePercent, before.idleTimePercent).

A LiteRT-LM GPU launch with an adapter (job.json gpuPreference, from a cells row's adapter=) runs under Windows'
per-app graphics preference: the value named the tool's full path under HKCU\Software\Microsoft\DirectX\
UserGpuPreferences is set right before the run and removed right after it, in a finally; the job stops when it cannot
be removed (every later run of the same exe would take that GPU). Any litert launch first removes a value it finds on
the tool (a job stopped mid-run leaves one). Such a run's gate also waits until the sum of every GPU engine's use is
under QuietGpuEnginePercent (the NVIDIA memory reading does not see the integrated GPU). The engine's GPU caches beside
a model carry no adapter in their names: before a GPU run whose adapter differs from the one that wrote its model's
caches, the job removes them (gpuCachePurge), and a GPU run that starts with none of its model's caches says so
(gpuCacheWrite: it compiles and writes them). Which adapter wrote which caches is kept in <LogDir>\gpu-caches.json
for a resumed job; at its end the job removes the caches an adapter run wrote, so that no later job reads them.

With -Undisturbed (a job nobody watches, windows/run_week.ps1) a run starts only when nothing else uses the host.
Disturbed is one that an SSH connection fell into, one during which adb.exe worked or the
network moved much (otherWork: a file on its way to a phone needs no connection to this host), or one beside which Windows'
search indexer used the CPU in the one-second sample before or after it (topProcesses). So is one that built its model's GPU
caches though it is not the first of its row: a run on the other GPU had taken them away (it comes back when no better one
came about: in no number, but its row keeps the others). It moves to <LogDir>\disturbed\ and is made
again at once, at most -Repeats times. The last run's JSON lists what was moved (repeated). In a complete row,
successful attempts that were moved aside have their own records and reasons. A run that finds Windows' own
work going on (the search indexer; for a run on the NPU or on a chosen adapter anything on the GPU and NPU engines, which
the indexer uses too) is put off. When the list is through, every run put off or still disturbed gets one more try, and all
of them together wait for that work at most -WindowsWaitMinutes. What is left is named with its reason in left-out.json,
and so is a run that -StopAt cut or whose tool or model file <JobDir>\not-ready.json says the host lacks (tools and models:
name -> why): the job itself ends OK.

With -MinFreeMemoryGiB no run starts while the host has less memory free, and with -MemoryFloorGiB a run during which it
had less at any moment is disturbed: what another program takes in the middle of a run makes the engine read its model from
the disk again. Every run's JSON has the free memory at its start and the lowest read of two a second (freeMemoryGiB).

With -OthersCoresLimit a run during which the other programs together used that many cores or more on average is disturbed too.
Every run's JSON says what they used (othersInside), from each process's own processor time.

With -AfterLongGpuSeconds a run on the processor starts that many seconds at the earliest after a run of 15 s or more on a GPU:
right behind one the processor of a laptop keeps a lower clock, for the better part of a minute.

With -RepeatBesideOthers as well (off unless a list asks for it) a run is also made again when other programs used half a core
or more, a whole core for a run on a GPU or an NPU, in the one-second sample before or after it (topProcesses, without the job
itself), or 0.6 of a core on average inside it (othersInside), two cores for a run on a GPU or an NPU: the work of its driver
counts there too. Such a run is good but for that: when it was made again -Repeats times, or when one more would keep the rest of the
list from ending by -StopAt, it stays where it is and othersBeside says why; one that was moved aside comes back when no
better one came about. What the rest of the list takes comes from each launch's seconds and from what the launches of this
job really took. Without the time for it no run is made again at once, whatever disturbed it.

Each run's JSON also carries three reads of the host taken around the engine process, sshConnections, otherWork and hostCpu;
without -Undisturbed none stops or flags a run.
otherWork: from the run's start to its end, the processor seconds of every adb.exe, and the MB (10^6 bytes) that the network
adapter which moved the most sent and received.
sshConnections: the SSH connections the host's sshd accepted from the run's start to its end, read after the run from the event log -SshLogName names (OpenSSH logs one "Accepted" event per connection), with
each one's second into the run; sessions opened before the run are not counted, the executor's wait among them (one
session from before the job's first run to its end; a wait session opened again after a drop counts in the run it
falls in). A null count carries the reason the log could not be read. hostCpu: each logical
processor's busy share (every process's) and its performance against its nominal performance (which can read over
100), averaged over the run from the Processor Information counters read right before the engine starts and right
after it exits; its lowest performance limit over the reads after the first (one every 5 s while the engine runs, and
the one after it exits); and its limit flags over all of them. The job's first read of those counters is the slow one
(0.7 to 6.3 s on 2026-11-07; job.log says how long) and happens before its first run; each later read takes a
millisecond or two. host.json lists each logical processor's efficiency class, core, last-level cache index and
maxMhz (cpuSets).

Each run's JSON holds the NVIDIA GPU's state, one nvidia-smi read each (Get-GpuSample), before the engine starts
(before.gpu) and after it exits (gpuAfter). On a GPU row's run the job waits -AfterGpuReadSeconds (default 2) after
that first read before it starts the engine; gpuReadToStartSeconds is the seconds measured from the read's end to the
run's start (the moment the job launches the engine; its process follows by engineStartSeconds), on every row.
With -GpuSampleSeconds N above 0, a GPU run's JSON also holds one read every
N s while its engine runs (gpuSamples, each labelled with its whole second into the run; gpuSampleWindows, the seconds
into the run, to the ms, at which each read started and ended); the default 0 takes none. gpuSampleSeconds is the N the
job ran with, engineStartSeconds when the engine's process started, in seconds from the run's start.

-EngineQos on (the default) takes Windows' power throttling off each run's engine process: right after the job finds
the engine's process (Find-Engine), it sets that process to High QoS, the level Windows gives a windowed app in the
foreground and in focus (SetProcessInformation, ProcessPowerThrottling: Version 1, ControlMask
PROCESS_POWER_THROTTLING_EXECUTION_SPEED, StateMask 0), and reads the value back (the state before the set is not
read). The engine has no window and is started through cmd.exe by this job, itself started by the executor through
WMI, so without the value Windows' own heuristics pick its level. off sets nothing, as the job did before -EngineQos.
alt sets it on every other run of a row, by a fixed rule: on the odd runs of the even rows (r00, r02, ...) and on the
even runs of the odd rows, so that one sitting holds both states of each row. Each run's JSON says what the job did
(engineQos): mode (-EngineQos); state (high: set; none: the mode set nothing for that run; no-pid: the job found no
engine process, so nothing was set; error: a step failed); error (the failed call and Windows' error code, Add-Type:
and the compiler's message when the type did not compile, or an exception's message); engineStartToSetSeconds, from
the engine process's start to the set; and the ControlMask and StateMask read back (readBack; a high whose read back
failed carries error in its place). Nothing in the harness judges it.

Written for the host side of scripts/windows_ssh_executor.py; the log and JSON shapes are what
scripts/run_windows_matrix.py write_records reads.
#>
param(
    [Parameter(Mandatory = $true)][string]$JobDir,
    [Parameter(Mandatory = $true)][string]$LogDir,
    [Parameter(Mandatory = $true)][string]$ModelDir,
    [Parameter(Mandatory = $true)][string]$EngineDir,
    [string]$BusyFile = "",
    [string]$BusyLabel = "windows-job",
    [string]$DeviceModel = "",
    [string]$LitertDirName = "litert",
    [int]$BusyMaxAgeMinutes = 120,
    [int]$BetweenRunsSeconds = 30,
    [int]$AfterLongGpuSeconds = 0,
    [int]$QuietCpuPercent = 25,
    [int]$QuietGpuMiB = 800,
    [int]$QuietGpuEnginePercent = 10,
    [int]$QuietWaitMinutes = 30,
    [string]$SshLogName = "OpenSSH/Operational",
    [int]$GpuSampleSeconds = 0,
    [int]$AfterGpuReadSeconds = 2,
    [ValidateSet("on", "off", "alt")][string]$EngineQos = "on",
    [string]$StopAt = "",
    [switch]$Undisturbed,
    [int]$Repeats = 2,
    [switch]$RepeatBesideOthers,
    [double]$WindowsWaitMinutes = 45,
    [int]$QuietPollSeconds = 30,
    [double]$MinFreeMemoryGiB = 0,
    [double]$MemoryFloorGiB = 0,
    [double]$OthersCoresLimit = 0,
    [double]$MinFreeDiskGiB = (5000000000 / 1GB),   # scripts/compare.py SPARE_BYTES outside the weekly job
    [switch]$PurgeEngineCaches
)

$ErrorActionPreference = "Stop"
$LitertExe = "litert_lm_advanced_main_windows.exe"
$LongGpuSeconds = 15     # -AfterLongGpuSeconds: a run on a GPU this long or longer
$SinceLongGpu = $null    # a stopwatch, started when the last one of them ended
$EngineQosError = ""     # why the High QoS call's type did not compile (-EngineQos on or alt)
$CurlExe = "$env:SystemRoot\System32\curl.exe"   # sends a llama-server launch its requests
$GpuPrefKey = "Software\Microsoft\DirectX\UserGpuPreferences"
$GpuCacheAdapter = @{}   # model file -> the adapter ("" = the engine's own choice) that wrote its GPU caches
$ModelShas = @{}         # path of a model file -> {bytes; written; sha256}, as Get-ModelSha last read or kept it
$MemoryReader = $null    # Windows' memory status (Get-FreeGiB); $false when it cannot be read here
$CpuCategory = $null     # the Processor Information counter category, once read
$CpuReadError = ""       # why the last read of it failed
$Repeated = @{}          # run name -> what -Undisturbed moved aside of it
$TookSeconds = @{}       # -RepeatBesideOthers: row and phase -> what its last launch took, its pause and reads included
$Pace = @{}              # and tool -> what its launches took in all, and what the job had reckoned for them
$WindowsWaited = New-Object Diagnostics.Stopwatch   # -Undisturbed: how long the runs waited for Windows' own work

function Write-Utf8([string]$Path, [string]$Text) {
    [IO.File]::WriteAllText($Path, $Text, (New-Object Text.UTF8Encoding($false)))
}

function Write-Json([string]$Path, $Value) {
    Write-Utf8 $Path ($Value | ConvertTo-Json -Depth 8)
}

function Say([string]$Text) {
    $line = "[{0}] {1}" -f (Get-Date -Format o), $Text
    [IO.File]::AppendAllText((Join-Path $LogDir "job.log"), "$line`r`n", (New-Object Text.UTF8Encoding($false)))
}

# Another process's marker younger than BusyMaxAgeMinutes holds this job back; an older one is stale.
function Wait-Busy {
    if (-not $BusyFile) { return }
    while (Test-Path $BusyFile) {
        $item = Get-Item $BusyFile
        $text = Get-Content $BusyFile -Raw -ErrorAction SilentlyContinue
        $age = ((Get-Date) - $item.LastWriteTime).TotalMinutes
        if ($text -like "$BusyLabel *") { break }
        if ($age -ge $BusyMaxAgeMinutes) { Say "busy marker is $([int]$age) min old, taken over: $text"; break }
        Say "waiting for the busy marker ($([int]$age) min old): $text"
        Start-Sleep -Seconds 60
    }
    Write-Utf8 $BusyFile "$BusyLabel $(Get-Date -Format o)"
}

function Clear-Busy {
    if ($BusyFile -and (Test-Path $BusyFile)) {
        $text = Get-Content $BusyFile -Raw -ErrorAction SilentlyContinue
        if ($text -like "$BusyLabel *") { Remove-Item $BusyFile -ErrorAction SilentlyContinue }
    }
}

function Get-GpuSample {
    $smi = Join-Path $env:SystemRoot "System32\nvidia-smi.exe"
    if (-not (Test-Path $smi)) { return $null }
    try {
        $q = "name,driver_version,pstate,temperature.gpu,clocks.current.graphics,clocks.current.memory,power.draw,utilization.gpu,memory.used"
        return ((& $smi "--query-gpu=$q" "--format=csv,noheader" 2>$null) -join " | ")
    } catch { return $null }
}

# The CPU every process used over one window of $Seconds, as a share of all logical processors (100 = all of them busy):
# each process's TotalProcessorTime read before and after the window, the Idle process (Id 0) left out. A process that
# started inside the window counts from zero, one that exited inside it is left out, one whose first read failed is
# left out, and a negative difference (a PID reused inside the window) is not counted. The quiet gate's reading; not
# the _Total "% Processor Time" counter (Get-ProcessorCounters), which under MSI Center's Extreme Performance has read
# well above the processes' load (2026-11-09 22:38: 26, 20 and 13 % against about 2 %). $null when the processes cannot
# be read.
function Get-CpuBusyPercent([double]$Seconds = 1) {
    try {
        $was = @{}
        foreach ($p in [Diagnostics.Process]::GetProcesses()) {
            try { $was[$p.Id] = $p.TotalProcessorTime.TotalMilliseconds } catch { $was[$p.Id] = $null }
        }
        $sw = [Diagnostics.Stopwatch]::StartNew()
        Start-Sleep -Milliseconds ([int]($Seconds * 1000))
        $used = 0.0
        foreach ($p in [Diagnostics.Process]::GetProcesses()) {
            if ($p.Id -eq 0) { continue }
            $from = 0.0
            if ($was.ContainsKey($p.Id)) {
                if ($null -eq $was[$p.Id]) { continue }
                $from = $was[$p.Id]
            }
            try { $d = $p.TotalProcessorTime.TotalMilliseconds - $from } catch { continue }
            if ($d -gt 0) { $used += $d }
        }
        return [math]::Round(100.0 * $used / ($sw.Elapsed.TotalMilliseconds * [Environment]::ProcessorCount), 1)
    } catch { return $null }
}

# The _Total instance of Windows' Processor counters in one read (Win32_PerfFormattedData_PerfOS_Processor): % Processor
# Time (the gate's reading in the earlier job) and % Idle Time, for the record only. Each $null when unread.
function Get-ProcessorCounters {
    $r = [ordered]@{ processorTimePercent = $null; idleTimePercent = $null }
    try {
        $c = Get-CimInstance Win32_PerfFormattedData_PerfOS_Processor -Filter "Name='_Total'"
        $r.processorTimePercent = $c.PercentProcessorTime
        $r.idleTimePercent = $c.PercentIdleTime
    } catch { }
    return $r
}

# Foreign load right before a run: the top processes by CPU time used over one second. A process that started within
# that second counts from zero: a build's compiler runs one short process per file, and a process that started after
# the first read never showed in a list built from the processes alive at both reads. Callers wrap it in @(): from a
# function, PowerShell 5.1 hands back one item as the item itself and none as AutomationNull, which ConvertTo-Json
# writes as a bare string and as {}; wrapped, the record holds a list (possibly empty) every time.
function Get-TopProcesses {     # a name only where Get-PublicName gives it: every run's JSON holds them
    try {
        $a = @{}
        Get-Process | ForEach-Object { $a[$_.Id] = $_.CPU }
        Start-Sleep -Seconds 1
        return @(Get-Process | ForEach-Object {
                $was = $a[$_.Id]
                if ($null -eq $was -and -not $a.ContainsKey($_.Id)) { $was = 0 }
                if ($null -ne $was -and $null -ne $_.CPU) {
                    [pscustomobject]@{ n = $_.ProcessName; s = [math]::Round($_.CPU - $was, 2) }
                }
            } | Where-Object { $_.s -ge 0.05 } | Sort-Object s -Descending | Select-Object -First 5 |
            ForEach-Object { "$(Get-PublicName $_.n) $($_.s)" })
    } catch { return @() }
}

# The name of a program as a record or a log may say it: the engines and Windows' own by name, every other one is "other". How
# much of the processor it took stands in the number behind it, whichever program it was.
function Get-PublicName([string]$Name) {
    if ($Name -match ('^(llama-(bench|server|cli)|litert_lm_advanced_main_windows|System|Registry|Memory Compression|Secure System|smss|csrss|wininit|winlogon|' +
            'services|lsass|svchost|dwm|fontdrvhost|explorer|sihost|taskhostw|RuntimeBroker|audiodg|spoolsv|WmiPrvSE|dllhost|conhost|cmd|powershell|pwsh|sshd|' +
            'MsMpEng|NisSrv|SearchIndexer|SearchHost|SearchProtocolHost|SearchFilterHost|WorkloadsSessionHost|TiWorker|TrustedInstaller|wuauclt|vmmem|vmmemWSL|wslservice)$')) {
        return $Name
    }
    return "other"
}

function Get-GpuMemoryMiB {
    $smi = Join-Path $env:SystemRoot "System32\nvidia-smi.exe"
    if (-not (Test-Path $smi)) { return 0 }
    try { return [int]((& $smi "--query-gpu=memory.used" "--format=csv,noheader,nounits" 2>$null) | Select-Object -First 1) } catch { return 0 }
}

# The sum of every GPU engine's use (all adapters, all processes) in percent; $null when the counters do not answer.
function Get-GpuEnginePercent {
    try {
        $e = @(Get-CimInstance Win32_PerfFormattedData_GPUPerformanceCounters_GPUEngine -ErrorAction Stop)
        if ($e.Count -eq 0) { return $null }
        return [math]::Round(($e | Measure-Object UtilizationPercentage -Sum).Sum, 1)
    } catch { return $null }
}

# The processes behind that use, the busiest first ("WorkloadsSessionHost 31 %"), "" when none shows.
function Get-GpuEngineUsers {
    try {
        $by = @{}
        foreach ($e in @(Get-CimInstance Win32_PerfFormattedData_GPUPerformanceCounters_GPUEngine -ErrorAction Stop)) {
            if ($e.UtilizationPercentage -gt 0 -and $e.Name -match '^pid_(\d+)_') { $by[$Matches[1]] += [double]$e.UtilizationPercentage }
        }
        return (@($by.Keys | Sort-Object { -$by[$_] } | Select-Object -First 2 | ForEach-Object {
                    $p = Get-Process -Id ([int]$_) -ErrorAction SilentlyContinue
                    "$(if ($p) { Get-PublicName $p.ProcessName } else { "other" }) $([int]$by[$_]) %" }) -join ", ")
    } catch { return "" }
}

# Whether a launch runs on the NPU or on a chosen adapter: -Undisturbed starts it on idle GPU and NPU engines only.
function Test-NeedsEngines($Launch) {
    return [bool]$Launch.gpuPreference -or (($Launch.args -join " ") -match "--backend=npu")
}

# Three one-second reads in a row (Get-CpuBusyPercent), so that one quiet second does not open the gate. -Engines (a
# run on a chosen adapter) also waits for the GPU engines.
function Wait-Quiet([switch]$Engines) {
    $deadline = (Get-Date).AddMinutes($QuietWaitMinutes)
    $last = ""
    while ($true) {
        $busy = @(1..3 | ForEach-Object { Get-CpuBusyPercent })
        $cpu = ($busy | Measure-Object -Maximum).Maximum
        $gpu = Get-GpuMemoryMiB
        $eng = $null
        if ($Engines) { $eng = Get-GpuEnginePercent }
        $engOk = (-not $Engines) -or ($null -eq $eng) -or ($eng -lt $QuietGpuEnginePercent)
        if ($cpu -lt $QuietCpuPercent -and $gpu -lt $QuietGpuMiB -and $engOk) { return "quiet" }
        if (Get-StopReason) { return "stopped" }
        $text = "host not quiet: cpu $cpu %, gpu memory $gpu MiB"
        if ($Engines) { $text += ", gpu engines $eng %" }
        if ((Get-Date) -ge $deadline) { Say "$text, past the $QuietWaitMinutes min wait: running"; return "timeout" }
        if ($text -ne $last) { Say $text; $last = $text }
        Start-Sleep -Seconds 30
    }
}

# The CPU seconds Windows' search indexer and its helpers have used so far.
function Get-IndexerSeconds {
    $s = 0.0
    foreach ($p in @(Get-Process SearchIndexer, SearchProtocolHost, SearchFilterHost -ErrorAction SilentlyContinue)) { if ($p.CPU) { $s += $p.CPU } }
    return $s
}

# The memory Windows can give a program now. One system call, so that a running engine does not notice it; $null when it
# cannot be read, which the job's log says once.
function Get-FreeGiB {
    if ($false -eq $MemoryReader) { return $null }
    try {
        if ($null -eq $MemoryReader) {
            Add-Type -AssemblyName Microsoft.VisualBasic
            $script:MemoryReader = New-Object Microsoft.VisualBasic.Devices.ComputerInfo
        }
        return [math]::Round($MemoryReader.AvailablePhysicalMemory / 1GB, 2)
    } catch {
        $script:MemoryReader = $false
        Say "free memory is not read on this host, so no run is held or repeated for it: $_"
        return $null
    }
}

# What moves without a connection to this host, counted from the start of each: the processor seconds of every adb.exe, and
# each network adapter's bytes (the same bytes can pass through several: the filters over an adapter, a Linux's switch).
function Get-Moved {
    $adb = 0.0
    foreach ($p in @(Get-Process adb -ErrorAction SilentlyContinue)) { if ($p.CPU) { $adb += $p.CPU } }
    $net = @{}
    foreach ($n in [Net.NetworkInformation.NetworkInterface]::GetAllNetworkInterfaces()) {
        if ("$($n.NetworkInterfaceType)" -eq "Loopback") { continue }
        try { $s = $n.GetIPStatistics() } catch { continue }      # an adapter that keeps no count says nothing
        $net[$n.Id] = [double]$s.BytesReceived + [double]$s.BytesSent
    }
    return @{ adb = $adb; net = $net }
}

function Get-MovedSince($Before) {
    $now = Get-Moved
    $mb = 0.0
    foreach ($id in $now.net.Keys) { if ($Before.net.ContainsKey($id)) { $mb = [math]::Max($mb, ($now.net[$id] - $Before.net[$id]) / 1e6) } }
    return [ordered]@{ adbCpuSeconds = [math]::Round([math]::Max(0, $now.adb - $Before.adb), 2); networkMB = [math]::Round($mb, 1) }
}

# What of that is work, over $Seconds: more than an adb.exe that passes a phone's commands on (under a twentieth of one
# processor), and than Windows' own small talk. A file sent from another host shows in the network too. The records hold
# both numbers, so the line can be drawn lower later.
function Get-MovedWork($Moved, [double]$Seconds, [double]$AdbLeast, [double]$MbLeast) {
    if ($null -eq $Moved) { return }
    if ($Moved.adbCpuSeconds -ge [math]::Max($AdbLeast, 0.05 * $Seconds)) { "adb.exe at work ($($Moved.adbCpuSeconds) s of a processor)" }
    if ($Moved.networkMB -ge [math]::Max($MbLeast, 0.5 * $Seconds)) { "the network busy ($($Moved.networkMB) MB)" }
}

# -Undisturbed: waits until nothing else uses the host -> "", or what still did. Others' work (the CPU, NVIDIA memory) is
# waited for at most -QuietWaitMinutes a run. Windows' own (its search indexer; with -Engines also what uses the GPU
# engines, the NPU's among them) can go on for an hour: at most $Minutes.
function Wait-Alone([switch]$Engines, [double]$Minutes) {
    $since = [Diagnostics.Stopwatch]::StartNew()
    $last = ""
    while ($true) {
        $indexer = Get-IndexerSeconds
        $moved = Get-Moved
        $sample = [Diagnostics.Stopwatch]::StartNew()
        $cpu = (@(1..3 | ForEach-Object { Get-CpuBusyPercent }) | Measure-Object -Maximum).Maximum
        $indexer = [math]::Abs((Get-IndexerSeconds) - $indexer)
        $moved = @(Get-MovedWork (Get-MovedSince $moved) $sample.Elapsed.TotalSeconds 0.15 2)
        $gpu = Get-GpuMemoryMiB
        $free = Get-FreeGiB
        $others = $moved
        if ($null -ne $free -and $free -lt $MinFreeMemoryGiB) { $others += "memory at $free GiB free, $MinFreeMemoryGiB needed" }
        $own = @()
        if ($cpu -ge $QuietCpuPercent) { $others += "processors at $cpu %" }
        if ($gpu -ge $QuietGpuMiB) { $others += "$gpu MiB of the NVIDIA memory in use" }
        if ($indexer -ge 0.05) { $own += "Windows' search indexer at work" }
        if ($Engines) {
            $eng = Get-GpuEnginePercent
            if ($null -ne $eng -and $eng -ge $QuietGpuEnginePercent) { $own += "GPU and NPU engines at $eng % ($(Get-GpuEngineUsers))" }
        }
        if (-not $others.Count -and -not $own.Count) { return "" }
        $text = ($others + $own) -join ", "
        if ($since.Elapsed.TotalMinutes -ge $(if ($own.Count) { $Minutes } else { $QuietWaitMinutes })) { return $text }
        if (Get-StopReason) { return $text }
        if ($text -ne $last) { Say "waiting: $text"; $last = $text }
        Start-Sleep -Seconds $QuietPollSeconds
    }
}

# Windows' per-app graphics preference of one exe (the value named its full path), through the registry API: the
# provider cmdlets read -Name as a wildcard.
function Get-GpuPreference([string]$Exe) {
    $k = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey($GpuPrefKey)
    if ($null -eq $k) { return $null }
    try { return $k.GetValue($Exe) } finally { $k.Close() }
}

function Set-GpuPreference([string]$Exe, [string]$Value) {
    $k = [Microsoft.Win32.Registry]::CurrentUser.CreateSubKey($GpuPrefKey)
    try { $k.SetValue($Exe, $Value, [Microsoft.Win32.RegistryValueKind]::String) } finally { $k.Close() }
}

# -> $true when no value is left on the exe
function Remove-GpuPreference([string]$Exe) {
    $k = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey($GpuPrefKey, $true)
    if ($null -ne $k) { try { $k.DeleteValue($Exe, $false) } finally { $k.Close() } }
    return ($null -eq (Get-GpuPreference $Exe))
}

# The engine's GPU caches of one model file (ml_drift's program and weight caches beside it). Callers wrap it in @().
function Get-GpuCaches([string]$ModelFile) {
    $path = Join-Path $ModelDir $ModelFile
    $rx = '^' + [regex]::Escape((Split-Path $path -Leaf)) + '_\d+(_\d+)?_mldrift_(program|weight)_cache\.bin$'
    return @(Get-ChildItem (Split-Path $path) -File | Where-Object { $_.Name -match $rx })
}

function Save-GpuCacheAdapter {
    Write-Json (Join-Path $LogDir "gpu-caches.json") $GpuCacheAdapter
}

# The SSH connections the host's sshd accepted between two times: how many, and each one's second after $From.
# OpenSSH logs every connection as three events of one id ("Accepted ...", "Received disconnect ...", "Disconnected
# ..."), so the message is what picks the connections. Get-WinEvent reports a window without events as the error
# NoMatchingEventsFound: a count of 0. The log is circular (1 MiB held about seven hours of the bench PC's SSH traffic
# on 2026-11-07): a window that starts before its oldest event is not counted. A null count carries the reason.
function Get-SshAccepted([datetime]$From, [datetime]$To) {
    try {
        $log = Get-WinEvent -ListLog $SshLogName -ErrorAction Stop
        if (-not $log.IsEnabled) { return [ordered]@{ accepted = $null; reason = "the $SshLogName log is not enabled" } }
        $oldest = Get-WinEvent -LogName $SshLogName -Oldest -MaxEvents 1 -ErrorAction SilentlyContinue
        if ($null -eq $oldest) { return [ordered]@{ accepted = $null; reason = "the $SshLogName log holds no event" } }
        if ($oldest.TimeCreated -gt $From) {
            return [ordered]@{ accepted = $null; reason = "the $SshLogName log's oldest event ($($oldest.TimeCreated.ToString('o'))) is later than the run's start" }
        }
        $events = @()
        try {
            $events = @(Get-WinEvent -FilterHashtable @{ LogName = $SshLogName; StartTime = $From; EndTime = $To } -ErrorAction Stop |
                    Where-Object { $_.Message -match '^sshd[^:]*: Accepted ' })
        } catch {
            if ($_.FullyQualifiedErrorId -notlike 'NoMatchingEventsFound*') { throw }
        }
        $at = @($events | Sort-Object TimeCreated | ForEach-Object { [math]::Round(($_.TimeCreated - $From).TotalSeconds, 1) })
        return [ordered]@{ accepted = $events.Count; atSeconds = $at }
    } catch {
        return [ordered]@{ accepted = $null; reason = "the $SshLogName log was not read: $($_.Exception.Message)" }
    }
}

# Every logical processor's Processor Information counters, raw, in one read inside this process (no WMI provider).
# $null when the counters do not answer ($CpuReadError says why).
function Read-CpuCounters {
    try {
        if ($null -eq $script:CpuCategory) {
            $script:CpuCategory = New-Object Diagnostics.PerformanceCounterCategory('Processor Information')
        }
        return , $script:CpuCategory.ReadCategory()
    } catch {
        $script:CpuReadError = $_.Exception.Message
        return $null
    }
}

# A run's performance limit is read every 5 s while the engine runs, the reads right before and after included: per
# logical processor the lowest % Performance Limit any read after the first held (an instantaneous counter: Calculate
# over two reads returns the newer one's value), and the Performance Limit Flags any read held, OR-ed. A read that
# fails is skipped; it never stops the run.
function New-CpuLimits { return [ordered]@{ reads = 0; last = $null; lowest = @{}; flags = @{} } }

function Add-CpuLimits($Acc, $Read) {
    if ($null -eq $Read) { return }
    try {
        if ($null -ne $Acc.last -and $Read.Contains('% Performance Limit')) {
            $prev = $Acc.last['% Performance Limit']
            foreach ($n in @($Read['% Performance Limit'].Keys)) {
                if ($n -match '^\d+,_total$' -or -not $prev.Contains($n)) { continue }
                $v = [Diagnostics.CounterSample]::Calculate($prev[$n].Sample, $Read['% Performance Limit'][$n].Sample)
                if (-not $Acc.lowest.ContainsKey($n) -or $v -lt $Acc.lowest[$n]) { $Acc.lowest[$n] = $v }
            }
        }
        if ($Read.Contains('Performance Limit Flags')) {
            foreach ($n in @($Read['Performance Limit Flags'].Keys)) {
                if ($n -match '^\d+,_total$') { continue }
                $f = [int64]$Read['Performance Limit Flags'][$n].RawValue
                if ($f -ne 0) { $Acc.flags[$n] = $(if ($Acc.flags.ContainsKey($n)) { $Acc.flags[$n] -bor $f } else { $f }) }
            }
        }
        $Acc.last = $Read
        $Acc.reads++
    } catch { }
}

# Each logical processor over one run, between two raw reads: busy (% Processor Time, every process's) and performance
# (% Processor Performance: the processor's average performance while executing instructions, against its nominal
# performance, which can read over 100). With $Limits (New-CpuLimits, at least two reads): the lowest performance limit
# and the limit flags of those reads; without: the limit and the flags of the second read. Keys are the counters'
# instances, "<group>,<processor>" and "_Total" (a group's own total is left out).
function Get-CpuDuringRun($Before, $After, $Limits = $null) {
    if ($null -eq $Before -or $null -eq $After) { return [ordered]@{ reason = "Processor Information not read: $CpuReadError" } }
    try {
        $names = @($After['% Processor Time'].Keys | Where-Object { $_ -notmatch '^\d+,_total$' } | Sort-Object {
                if ($_ -eq '_total') { [int]::MaxValue } else { $g, $p = $_ -split ','; [int]$g * 1000 + [int]$p } })
        $out = [ordered]@{ seconds = $null; busyPercent = [ordered]@{}; performancePercent = [ordered]@{};
            performanceLimitPercent = [ordered]@{}; performanceLimitFlags = [ordered]@{} }
        $useReads = ($null -ne $Limits) -and ($Limits.reads -ge 2)
        $maps = [ordered]@{ '% Processor Time' = 'busyPercent'; '% Processor Performance' = 'performancePercent' }
        if (-not $useReads) { $maps['% Performance Limit'] = 'performanceLimitPercent' }
        foreach ($n in $names) {
            $key = $(if ($n -eq '_total') { '_Total' } else { $n })
            foreach ($c in $maps.Keys) {
                if (-not $After.Contains($c)) { continue }
                $v = [Diagnostics.CounterSample]::Calculate($Before[$c][$n].Sample, $After[$c][$n].Sample)
                $out[$maps[$c]][$key] = [math]::Round($v, 1)
            }
            if ($useReads) {
                if ($Limits.lowest.ContainsKey($n)) { $out.performanceLimitPercent[$key] = [math]::Round($Limits.lowest[$n], 1) }
                if ($Limits.flags.ContainsKey($n)) { $out.performanceLimitFlags[$key] = $Limits.flags[$n] }
            } elseif ($After.Contains('Performance Limit Flags')) {
                $f = [int64]$After['Performance Limit Flags'][$n].RawValue
                if ($f -ne 0) { $out.performanceLimitFlags[$key] = $f }
            }
        }
        if ($useReads) { $out['limitReads'] = $Limits.reads }
        $s0 = $Before['% Processor Time']['_total'].Sample
        $s1 = $After['% Processor Time']['_total'].Sample
        $out.seconds = [math]::Round(($s1.TimeStamp100nSec - $s0.TimeStamp100nSec) / 1e7, 3)
        return $out
    } catch {
        return [ordered]@{ reason = "Processor Information: $($_.Exception.Message)" }
    }
}

# Each logical processor's efficiency class (Windows' class of its core: a higher one is faster and less
# power-efficient), core and last-level cache index (GetSystemCpuSetInformation; processors with the same index share
# that cache) and the MaxMhz that CallNtPowerInformation's ProcessorInformation reports for it, for reading hostCpu.
# Callers wrap it in @().
function Get-CpuSets {
    try {
        if (-not ('BenchCpuSets' -as [type])) {
            Add-Type -TypeDefinition @"
using System; using System.Runtime.InteropServices;
public static class BenchCpuSets {
  [DllImport("kernel32.dll", SetLastError=true)]
  public static extern bool GetSystemCpuSetInformation(IntPtr info, uint len, out uint ret, IntPtr proc, uint flags);
  [DllImport("powrprof.dll")]
  public static extern uint CallNtPowerInformation(int level, IntPtr input, uint inputLen, IntPtr output, uint outputLen);
}
"@
        }
        $mhz = @{}
        $count = [Environment]::ProcessorCount
        $pbuf = [Runtime.InteropServices.Marshal]::AllocHGlobal(24 * $count)
        try {
            # ProcessorInformation (11): one PROCESSOR_POWER_INFORMATION of six ULONGs per logical processor
            if ([BenchCpuSets]::CallNtPowerInformation(11, [IntPtr]::Zero, 0, $pbuf, [uint32](24 * $count)) -eq 0) {
                for ($i = 0; $i -lt $count; $i++) {
                    $mhz[[Runtime.InteropServices.Marshal]::ReadInt32($pbuf, 24 * $i)] = [Runtime.InteropServices.Marshal]::ReadInt32($pbuf, 24 * $i + 4)
                }
            }
        } finally { [Runtime.InteropServices.Marshal]::FreeHGlobal($pbuf) }
        [uint32]$len = 0
        [void][BenchCpuSets]::GetSystemCpuSetInformation([IntPtr]::Zero, 0, [ref]$len, [IntPtr]::Zero, 0)
        $buf = [Runtime.InteropServices.Marshal]::AllocHGlobal([int]$len)
        $sets = @()
        try {
            if (-not [BenchCpuSets]::GetSystemCpuSetInformation($buf, $len, [ref]$len, [IntPtr]::Zero, 0)) { throw "GetSystemCpuSetInformation failed" }
            $off = 0
            while ($off -lt $len) {
                $size = [Runtime.InteropServices.Marshal]::ReadInt32($buf, $off)
                $lp = [int][Runtime.InteropServices.Marshal]::ReadByte($buf, $off + 14)
                $sets += [ordered]@{
                    group           = [int][Runtime.InteropServices.Marshal]::ReadInt16($buf, $off + 12)
                    lp              = $lp
                    core            = [int][Runtime.InteropServices.Marshal]::ReadByte($buf, $off + 15)
                    llc             = [int][Runtime.InteropServices.Marshal]::ReadByte($buf, $off + 16)
                    efficiencyClass = [int][Runtime.InteropServices.Marshal]::ReadByte($buf, $off + 18)
                    maxMhz          = $(if ($mhz.ContainsKey($lp)) { $mhz[$lp] } else { $null })
                }
                $off += $size
            }
        } finally { [Runtime.InteropServices.Marshal]::FreeHGlobal($buf) }
        return $sets
    } catch { return @("not read: $($_.Exception.Message)") }
}

# The sha256 of a model file. A file of several GB is read once: the hash is kept beside it (<file>.sha256.json) with the
# size and the time of writing it was read at, and read again only when one of the two has changed.
function Get-ModelSha([string]$Path) {
    $item = Get-Item -LiteralPath $Path
    $bytes = [int64]$item.Length
    $written = [string]$item.LastWriteTimeUtc.Ticks
    $beside = "$Path.sha256.json"
    $kept = $ModelShas[$Path]
    if (-not $kept -and (Test-Path -LiteralPath $beside)) {
        try { $kept = Get-Content -LiteralPath $beside -Raw | ConvertFrom-Json } catch { $kept = $null }
    }
    if (-not ($kept -and [int64]$kept.bytes -eq $bytes -and [string]$kept.written -eq $written -and [string]$kept.sha256 -match "^[0-9a-f]{64}$")) {
        $clock = [Diagnostics.Stopwatch]::StartNew()
        $kept = [ordered]@{ bytes = $bytes; written = $written; sha256 = (Get-FileHash -Algorithm SHA256 -LiteralPath $Path).Hash.ToLower() }
        Say "read the sha256 of $(Split-Path $Path -Leaf) in $([int]$clock.Elapsed.TotalSeconds) s: $($kept.sha256)"
        try { Write-Json $beside $kept } catch { Say "the sha256 is not kept beside the file: $_" }
    }
    $ModelShas[$Path] = $kept
    return [string]$kept.sha256
}

# {file name: sha256} of the files a model of that name lies in (a GGUF in numbered shards is named by its first one).
# A file that cannot be read is named in job.log and left out: the run is measured, its record lacks the hash.
function Get-ModelShas([string]$Name) {
    $names = @($Name)
    if ($Name -match '^(.+)-\d{5}-of-(\d{5})(\.\w+)$') {
        $stem = $Matches[1]; $count = $Matches[2]; $ext = $Matches[3]
        $names = @(1..[int]$count | ForEach-Object { "{0}-{1:d5}-of-{2}{3}" -f $stem, $_, $count, $ext })
    }
    $shas = [ordered]@{}
    foreach ($n in $names) {
        # A link for another release is in a folder of its own. The record names the same file.
        try { $shas[(Split-Path $n -Leaf)] = Get-ModelSha (Join-Path $ModelDir $n) } catch { Say "no sha256 of ${n}: $_" }
    }
    return $shas
}

function Get-BenchUnit {
    # which single PC: the first ten digits of the SHA-256 of the random id that Windows gave itself, as scripts/which_unit.py does it
    try {
        $id = ([string](Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\Cryptography').MachineGuid).Trim()
        if (-not $id) { return $null }
        $hash = [Security.Cryptography.SHA256]::Create().ComputeHash([Text.Encoding]::UTF8.GetBytes($id))
        return [BitConverter]::ToString($hash).Replace('-', '').Substring(0, 10).ToLowerInvariant()
    } catch { return $null }
}

function Get-HostFacts {
    $cs = Get-CimInstance Win32_ComputerSystem
    $os = Get-CimInstance Win32_OperatingSystem
    # The update build revision: Win32_OperatingSystem.Version stops at the build (10.0.26200), and the 2026-11-06
    # update on the bench PC moved only this number (26200.6899 to 26200.9711), so the record names it.
    $ubr = (Get-ItemProperty "HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion" -ErrorAction SilentlyContinue).UBR
    $battery = Get-CimInstance Win32_Battery -ErrorAction SilentlyContinue | Select-Object -First 1
    $state = "unknown"
    if ($battery) {
        $state = switch ([int]$battery.BatteryStatus) { 1 { "discharging" } 2 { "ac" } 3 { "full" } 6 { "charging" } default { "other-$($battery.BatteryStatus)" } }
    }
    $npu = Get-CimInstance Win32_PnPSignedDriver -ErrorAction SilentlyContinue |
        Where-Object { $_.DeviceName -match "AI Boost|\bNPU\b" } | Select-Object -First 1
    $gpus = @(Get-CimInstance Win32_VideoController | ForEach-Object {
            [ordered]@{ name = $_.Name; driverVersion = $_.DriverVersion; adapterRamBytes = $_.AdapterRAM }
        })
    $scheme = ((& powercfg /getactivescheme) -join " ")
    $binaries = [ordered]@{}
    $others = @($job.launches | ForEach-Object { [string]$_.tool } | Where-Object { $_.Contains("@") } | Select-Object -Unique)
    foreach ($tool in @("litert", "llama-cpu", "llama-gpu", "llama-cuda", "openvino") + $others) {
        $dir = Get-ToolDir $tool
        if (-not (Test-Path $dir)) { continue }
        Get-ChildItem $dir -File | Where-Object { $_.Extension -in ".exe", ".dll" } | ForEach-Object {
            $sha = (Get-FileHash -Algorithm SHA256 $_.FullName).Hash.ToLower()
            $key = if ($tool -eq "litert" -and $_.Name -eq $LitertExe) { $LitertExe } else { "$tool/$($_.Name)" }
            $binaries[$key] = $sha
        }
    }
    return [ordered]@{
        model           = $(if ($DeviceModel) { $DeviceModel } else { $cs.Model })
        manufacturer    = $cs.Manufacturer
        systemModel     = $cs.Model
        unit            = Get-BenchUnit
        os              = $(if ($ubr) { "$($os.Caption) $($os.Version).$ubr" } else { "$($os.Caption) $($os.Version)" })
        cpu             = (Get-CimInstance Win32_Processor | Select-Object -First 1).Name.Trim()
        gpus            = $gpus
        memoryBytes     = [int64]$cs.TotalPhysicalMemory
        batteryState    = $state
        batteryLevel    = $(if ($battery) { [int]$battery.EstimatedChargeRemaining } else { $null })
        powerScheme     = $scheme
        npuDriver       = $(if ($npu) { "$($npu.DeviceName) $($npu.DriverVersion)" } else { $null })
        binaries        = $binaries
        cpuSets         = @(Get-CpuSets)
    }
}

function Resolve-Arg([string]$Arg, [string]$ToolDir) {
    $a = $Arg.Replace("{job}", $JobDir).Replace("{tool_dir}", $ToolDir)
    $m = [regex]::Match($a, "\{model:([^}]+)\}")
    if ($m.Success) {
        $a = $a.Replace($m.Value, (Join-Path $ModelDir $m.Groups[1].Value))
    }
    return $a
}

# job.json args are cmd.exe-safe words already (run_windows_matrix.lab_args); only a path this host
# substituted can bring a blank, and only a word without quotes of its own is wrapped.
function Quote-Arg([string]$Arg) {
    if ($Arg -notmatch '\s' -or $Arg.Contains('"')) { return $Arg }
    return '"' + $Arg + '"'
}

function Get-ToolDir([string]$Tool) {
    if ($Tool -eq "litert") { return Join-Path $EngineDir $LitertDirName }
    if ($Tool -like "litert@*") { return Join-Path $EngineDir "litert-$($Tool.Split('@')[1])" }
    return Join-Path $EngineDir $Tool
}

function Get-Tool($Launch) {
    if ($Launch.tool -like "litert*") { return Join-Path (Get-ToolDir $Launch.tool) $LitertExe }
    return Join-Path (Get-ToolDir $Launch.tool) $(if ($Launch.exe) { [string]$Launch.exe } else { "llama-cli.exe" })
}

# -StopAt as a UTC time, $null when it was not given. A text of another form throws, and the job ends before its first run.
function Get-StopTime {
    if (-not $StopAt) { return $null }
    return [DateTime]::ParseExact($StopAt, "yyyy-MM-dd'T'HH:mm:ss'Z'", [Globalization.CultureInfo]::InvariantCulture,
        [Globalization.DateTimeStyles]"AssumeUniversal, AdjustToUniversal")
}

# Where a launch computes.
function Test-OnProcessor($Launch) { return ([string]$Launch.tool).Split("@")[0] -eq "llama-cpu" -or ($Launch.args -join " ") -match "--backend=cpu" }
function Test-OnGpu($Launch) { return ([string]$Launch.tool).Split("@")[0] -in "llama-gpu", "llama-cuda" -or ($Launch.args -join " ") -match "--backend=gpu" }

# The seconds a launch still has to wait for -AfterLongGpuSeconds, 0 when it may start.
function Get-GpuRest($Launch) {
    if ($null -eq $script:SinceLongGpu -or -not (Test-OnProcessor $Launch)) { return 0.0 }
    return [math]::Max(0.0, $AfterLongGpuSeconds - $script:SinceLongGpu.Elapsed.TotalSeconds)
}

function Wait-GpuRest($Launch, [string]$Name) {
    $rest = Get-GpuRest $Launch
    if ($rest -le 0) { return }
    Say "$Name waits $([math]::Ceiling($rest)) s: on the processor, after a long run on a GPU"
    while ((Get-GpuRest $Launch) -gt 0 -and -not (Get-StopReason)) { Start-Sleep -Milliseconds 500 }
}

# Why no further run starts, "" = go on: the time of -StopAt, or a file job.stop in the log folder (whoever started the job
# asks it to end after the run it is in).
function Get-StopReason {
    if ($null -ne $script:stopTime -and [DateTime]::UtcNow -ge $script:stopTime) { return "the time of -StopAt ($StopAt) has passed" }
    if (Test-Path -LiteralPath (Join-Path $LogDir "job.stop")) { return "job.stop is in the log folder" }
    return ""
}

function Find-Engine([int]$ParentId, [string]$ExeName) {
    for ($i = 0; $i -lt 40; $i++) {
        $child = Get-CimInstance Win32_Process -Filter "ParentProcessId=$ParentId" -ErrorAction SilentlyContinue |
            Where-Object { $_.Name -ieq $ExeName } | Select-Object -First 1
        if ($child) {
            try { return Get-Process -Id $child.ProcessId -ErrorAction Stop } catch { return $null }
        }
        Start-Sleep -Milliseconds 250
    }
    return $null
}

# The processor seconds of the engine's process so far; $Last where they cannot be read. PowerShell hands back $null for a
# property whose read failed, without an error, so a read after the process's end must not take the last good one away.
function Get-EngineCpuSeconds($Engine, $Last) {
    try { $time = $Engine.TotalProcessorTime } catch { $time = $null }
    if ($null -eq $time) { return $Last }
    return $time.TotalSeconds
}

# The processor seconds of every process so far, by its id. The whole host's counters would say it in one read, but they have read
# far above the processes' load (Get-CpuBusyPercent).
function Get-ProcessSeconds {
    $out = @{}
    foreach ($p in [Diagnostics.Process]::GetProcesses()) {
        if ($p.Id -eq 0) { continue }
        $time = $null
        try { $time = $p.TotalProcessorTime } catch { }
        $out[$p.Id] = @{ name = $p.ProcessName; seconds = $(if ($null -ne $time) { $time.TotalSeconds } else { $null }) }
    }
    return $out
}

# Whose program it is: "tools" (what this bench and the work beside it start), "system" (Windows' own, or one whose file cannot be
# read) or "other". A record says no more than that; the names stay on the host.
function Get-ProgramClass([int]$Id, [string]$Name) {
    if ($Name -match '^(powershell|pwsh|conhost|ssh|sshd.*|scp|sftp-server|adb|python.*|wsl.*|vmmem.*|llama-.*|litert_.*)$') { return "tools" }
    $path = $(try { (Get-Process -Id $Id -ErrorAction Stop).Path } catch { $null })
    if (-not $path -or $path -like "$env:SystemRoot\*" -or $path -like "*\Windows Defender\*") { return "system" }
    return "other"
}

# What the programs that are not in $Own used between two reads of Get-ProcessSeconds, in cores on average: together, and by
# class (Get-ProgramClass; one under 0.02 cores is in the sum alone). One that began in between counts from zero; one that ended
# in between is not seen. The five busiest go by name into others-at-work.log beside the engines' folder, which no list takes along.
function Get-OthersInside([string]$Run, $Before, $After, [double]$Seconds, $Own) {
    $used = @()
    foreach ($id in $After.Keys) {
        $now = $After[$id]
        if ($Own -contains $id -or $null -eq $now.seconds) { continue }
        $from = 0.0
        if ($Before.ContainsKey($id) -and $Before[$id].name -eq $now.name) {
            if ($null -eq $Before[$id].seconds) { continue }
            $from = $Before[$id].seconds
        }
        if ($now.seconds -gt $from) { $used += [pscustomobject]@{ id = $id; name = $now.name; cores = ($now.seconds - $from) / $Seconds } }
    }
    $out = [ordered]@{ cores = 0.0; system = 0.0; tools = 0.0; other = 0.0 }
    foreach ($u in $used) {
        $out.cores += $u.cores
        if ($u.cores -ge 0.02) { $out[(Get-ProgramClass $u.id $u.name)] += $u.cores }
    }
    foreach ($k in @($out.Keys)) { $out[$k] = [math]::Round($out[$k], 2) }
    $names = @($used | Sort-Object cores -Descending | Select-Object -First 5 | ForEach-Object { "$($_.name) $([math]::Round($_.cores, 2))" }) -join ", "
    try { [IO.File]::AppendAllText((Join-Path (Split-Path $EngineDir) "others-at-work.log"), "$(Get-Date -Format s) $Run $($out.cores): $names`r`n") } catch { }
    return $out
}

# The order of the runs: every run of a launch entry, then the next entry; neighbours that name the same `turn` take turns
# (run 1 of each, then run 2 of each).
function Get-RunOrder($Launches) {
    $i = 0
    while ($i -lt $Launches.Count) {
        $j = $i
        while ($Launches[$i].turn -and $j + 1 -lt $Launches.Count -and $Launches[$j + 1].turn -eq $Launches[$i].turn) { $j++ }
        $most = ($Launches[$i..$j] | ForEach-Object { [int]$_.runs } | Measure-Object -Maximum).Maximum
        for ($r = 1; $r -le $most; $r++) {
            for ($k = $i; $k -le $j; $k++) { if ($r -le [int]$Launches[$k].runs) { [pscustomobject]@{ row = $k; run = $r } } }
        }
        $i = $j + 1
    }
}

# ---- a llama-server launch (job.json passes, request): the same request sent several times to one engine process ----

function Get-EpochText([datetime]$At) {
    $ms = ([DateTimeOffset]$At.ToUniversalTime()).ToUnixTimeMilliseconds()
    return ($ms / 1000.0).ToString("F3", [Globalization.CultureInfo]::InvariantCulture)
}

# The text of a file another process still writes; "" when it is not there yet.
function Read-SharedText([string]$Path) {
    if (-not (Test-Path -LiteralPath $Path)) { return "" }
    $stream = [IO.File]::Open($Path, [IO.FileMode]::Open, [IO.FileAccess]::Read, [IO.FileShare]"ReadWrite, Delete")
    try { return (New-Object IO.StreamReader($stream, [Text.Encoding]::UTF8)).ReadToEnd() } finally { $stream.Dispose() }
}

function New-ServerRun($Launch, [string]$Name) {
    return [ordered]@{
        passes = [int]$Launch.passes
        request = Join-Path $JobDir ([string]$Launch.request)
        engineLog = Join-Path $LogDir "$Name.server.log"
        answers = @(1..([int]$Launch.passes) | ForEach-Object { Join-Path $LogDir "$Name.answer$_" })
        clock = Join-Path $LogDir "$Name.curl"
        launchedAt = $null; readyAt = $null; sentAt = $null; port = $null; client = $null; curlExit = $null
        seconds = @(); why = ""
    }
}

# One look at a server launch, from the run's loop. When the server says where it listens (after the load and its own
# warm-up), one curl sends the request `passes` times, one after the other with nothing between them, as LiteRT-LM's
# iterations follow each other. $true = the answers are in or the client failed (why): the engine can go.
function Step-ServerRun($S, [int]$TimeoutSeconds) {
    if (-not $S.client) {
        $m = [regex]::Match((Read-SharedText $S.engineLog), 'listening on http://(?:127\.0\.0\.1|localhost):(\d+)')
        if (-not $m.Success) { return $false }
        $S.port = [int]$m.Groups[1].Value
        $S.readyAt = Get-Date
        $one = "-sS --max-time $TimeoutSeconds -H `"Content-Type: application/json`" --data-binary `"@$($S.request)`" -w `"%{time_total}\n`""
        $words = @($S.answers | ForEach-Object { "$one -o `"$_`" http://127.0.0.1:$($S.port)/v1/chat/completions" })
        $S.sentAt = Get-Date
        $S.client = Start-Process -FilePath $CurlExe -ArgumentList ("--fail-early " + ($words -join " --next ")) `
            -RedirectStandardOutput $S.clock -RedirectStandardError "$($S.clock).err" -WindowStyle Hidden -PassThru
        $null = $S.client.Handle   # keeps ExitCode readable after the exit
        return $false
    }
    if (-not $S.client.HasExited) { return $false }
    $S.client.WaitForExit()
    $S.curlExit = [int]$S.client.ExitCode
    $S.seconds = @((Read-SharedText $S.clock) -split "\s+" | Where-Object { $_ } | ForEach-Object {
            [double]::Parse($_, [Globalization.CultureInfo]::InvariantCulture) })
    if ($S.curlExit -ne 0) { $S.why = "curl exit $($S.curlExit): $(((Read-SharedText "$($S.clock).err") -replace '\s+', ' ').Trim())" }
    elseif ($S.seconds.Count -ne $S.passes) { $S.why = "curl reported $($S.seconds.Count) of $($S.passes) passes" }
    else { $S.why = "ok" }
    return $true
}

# The run's log in the form android/bench/parsers.py parse_llama_two_pass reads: when each pass began and ended, the
# answers as they came, the server's own log, and how the launch ended. The parts are removed after it is written.
function Write-ServerLog($S, [string]$LogPath, $EngineExit) {
    if (-not $S.why) { $S.why = $(if ($S.readyAt) { "the server ended before the answers were in" } else { "the server ended before it was ready" }) }
    $out = New-Object Text.StringBuilder
    $say = { param($line) $null = $out.Append("$line`n") }
    & $say "===TWO_PASS launch $(Get-EpochText $S.launchedAt)==="
    if ($S.readyAt) { & $say "===TWO_PASS ready $(Get-EpochText $S.readyAt)===" }
    if ($S.client) {
        $at = $S.sentAt
        # curl reports a time for each request it began; none at all: the first one was cut
        for ($i = 0; $i -lt [math]::Min($S.passes, [math]::Max(1, $S.seconds.Count)); $i++) {
            & $say "===TWO_PASS pass $($i + 1) start $(Get-EpochText $at) ceilings==="
            if ($i -ge $S.seconds.Count) { break }
            $at = $at.AddSeconds($S.seconds[$i])
            & $say "===TWO_PASS pass $($i + 1) end $(Get-EpochText $at)==="
        }
        for ($i = 0; $i -lt $S.passes; $i++) {
            if (-not (Test-Path -LiteralPath $S.answers[$i])) { continue }
            & $say "===TWO_PASS answer $($i + 1)==="
            & $say (Read-SharedText $S.answers[$i])
        }
    }
    & $say "===TWO_PASS server log==="
    & $say (Read-SharedText $S.engineLog)
    & $say "===TWO_PASS stopped $(if ($null -eq $EngineExit) { '-' } else { $EngineExit }) $($S.why)==="
    Write-Utf8 $LogPath $out.ToString()
    foreach ($part in @($S.engineLog, $S.clock, "$($S.clock).err") + $S.answers) {
        if (Test-Path -LiteralPath $part) { Remove-Item -LiteralPath $part }
    }
}

# The type behind -EngineQos, compiled once before the first run so that no run waits for the compiler. Not compiled
# for -EngineQos off.
function Initialize-EngineQos {
    if ($EngineQos -eq "off" -or ('BenchEngineQos' -as [type])) { return }
    try {
        Add-Type -TypeDefinition @"
using System; using System.Runtime.InteropServices;
public static class BenchEngineQos {
  [StructLayout(LayoutKind.Sequential)]
  struct PowerThrottlingState { public uint Version; public uint ControlMask; public uint StateMask; }
  [DllImport("kernel32.dll", SetLastError=true)] static extern IntPtr OpenProcess(uint access, bool inherit, int pid);
  [DllImport("kernel32.dll", SetLastError=true)] static extern bool CloseHandle(IntPtr handle);
  [DllImport("kernel32.dll", SetLastError=true)]
  static extern bool SetProcessInformation(IntPtr process, int infoClass, ref PowerThrottlingState info, uint size);
  [DllImport("kernel32.dll", SetLastError=true)]
  static extern bool GetProcessInformation(IntPtr process, int infoClass, ref PowerThrottlingState info, uint size);
  // High QoS on one process: ProcessPowerThrottling (4), Version 1, ControlMask EXECUTION_SPEED (1), StateMask 0,
  // through a handle with PROCESS_SET_INFORMATION | PROCESS_QUERY_LIMITED_INFORMATION. -> { step, Windows error,
  // ControlMask and StateMask read back }: step 0 = set and read back, 1 = OpenProcess failed,
  // 2 = SetProcessInformation failed, 3 = set, but the read back failed.
  public static int[] High(int pid) {
    IntPtr h = OpenProcess(0x0200 | 0x1000, false, pid);
    if (h == IntPtr.Zero) return new int[] { 1, Marshal.GetLastWin32Error(), -1, -1 };
    try {
      uint size = (uint)Marshal.SizeOf(typeof(PowerThrottlingState));
      PowerThrottlingState s = new PowerThrottlingState();
      s.Version = 1; s.ControlMask = 1; s.StateMask = 0;
      if (!SetProcessInformation(h, 4, ref s, size)) return new int[] { 2, Marshal.GetLastWin32Error(), -1, -1 };
      PowerThrottlingState r = new PowerThrottlingState();
      r.Version = 1;
      if (!GetProcessInformation(h, 4, ref r, size)) return new int[] { 3, Marshal.GetLastWin32Error(), -1, -1 };
      return new int[] { 0, 0, (int)r.ControlMask, (int)r.StateMask };
    } finally { CloseHandle(h); }
  }
}
"@
    } catch { $script:EngineQosError = ($_.Exception.Message -replace '\s+', ' ') }
}

# High QoS on the run's engine process (-EngineQos on, and alt's runs that ask for it) -> the run JSON's engineQos.
function Set-EngineQos($Engine) {
    $out = [ordered]@{ mode = $EngineQos; state = "error" }
    if ($script:EngineQosError) { $out["error"] = "Add-Type: $script:EngineQosError"; return $out }
    try {
        $res = [BenchEngineQos]::High([int]$Engine.Id)
        $setAt = Get-Date
        try { $out["engineStartToSetSeconds"] = [math]::Round(($setAt - $Engine.StartTime).TotalSeconds, 3) } catch { }
        $step = @("", "OpenProcess", "SetProcessInformation", "GetProcessInformation")[$res[0]]
        if ($res[0] -eq 0 -or $res[0] -eq 3) { $out.state = "high" }
        if ($res[0] -eq 0) { $out["readBack"] = [ordered]@{ controlMask = $res[2]; stateMask = $res[3] } }
        if ($res[0] -ne 0) { $out["error"] = "${step}: Windows error $($res[1])" }
    } catch {
        $out["error"] = ($_.Exception.Message -replace '\s+', ' ')
    }
    return $out
}

function Read-Weights([string]$Tool, [string]$Path) {
    $snapshot = & $Tool -B (Join-Path $JobDir 'cpu_weights.py') $Path
    if ($LASTEXITCODE -ne 0) { throw "Cannot read the CPU weight cache at $Path" }
    return $snapshot
}

function Invoke-Run($Launch, [int]$RowIndex, [int]$RunIndex, [int]$TimeoutSeconds) {
    $name = "$($Launch.id)_run$RunIndex"
    $metaPath = Join-Path $LogDir "$name.json"
    if (Test-Path $metaPath) { Say "$name kept from an earlier start"; return }
    $logPath = Join-Path $LogDir "$name.log"
    $tool = Get-Tool $Launch
    # before anything of this run is read or timed: the model file the run will load, by its bytes (kept since the job's
    # start, so only a file that changed meanwhile is read here)
    $modelSha = [ordered]@{}
    if (($Launch.args -join " ") -match "\{model:([^}]+)\}") { $modelSha = Get-ModelShas $Matches[1] }
    if ($Launch.drafterFile) {
        $draft = Get-ModelShas $Launch.drafterFile
        foreach ($file in $draft.Keys) { $modelSha[$file] = $draft[$file] }
    }
    $words = @($Launch.args | ForEach-Object { Quote-Arg (Resolve-Arg $_ (Split-Path $tool)) })
    $argLine = $words -join " "
    $weights = $null
    if ($Launch.args -contains '--cache-dir') {
        $weights = Resolve-Arg $Launch.args[([array]::IndexOf($Launch.args, '--cache-dir') + 1)] (Split-Path $tool)
        $weightsBefore = Read-Weights $tool $weights
    }
    # a llama-server launch: the engine's own output goes to a file of its own, and the run's log is written after the run
    $server = $(if ($Launch.passes) { New-ServerRun $Launch $name } else { $null })
    $serverDone = $false
    $inner = "`"$tool`" $argLine < NUL > `"$(if ($server) { $server.engineLog } else { $logPath })`" 2>&1"

    $saved = @{}
    $envText = ""
    if ($Launch.env) {
        foreach ($p in $Launch.env.PSObject.Properties) {
            $saved[$p.Name] = [Environment]::GetEnvironmentVariable($p.Name, "Process")
            $value = $p.Value -replace "%PATH%", $env:Path
            [Environment]::SetEnvironmentVariable($p.Name, $value, "Process")
            if ($p.Name -ne "Path") { $envText += "$($p.Name)=$($p.Value) " }
        }
    }

    # A LiteRT-LM GPU run on a chosen adapter (gpuPreference) and its model's GPU caches (see the head of this file).
    $kind = ([string]$Launch.tool).Split("@")[0]   # the tool, whichever release of it
    $isGpu = ($kind -eq "litert") -and (($Launch.args -join " ") -match "--backend=gpu")
    # Any GPU row, llama.cpp's too: -GpuSampleSeconds and -AfterGpuReadSeconds apply to these.
    $gpuRow = Test-OnGpu $Launch
    $want = [string]$Launch.gpuPreference
    $adapter = [string]$Launch.adapter
    $leftover = $null
    if ($kind -eq "litert") {
        $leftover = Get-GpuPreference $tool
        if ($null -ne $leftover) {
            if (-not (Remove-GpuPreference $tool)) { throw "the GpuPreference value on $tool ($leftover) could not be removed" }
            Say "$name removed a GpuPreference value left on the tool: $leftover"
        }
    }
    $purged = @()
    $cacheWrite = $null
    if ($isGpu -and $Launch.modelFile) {
        $mf = [string]$Launch.modelFile
        $have = @(Get-GpuCaches $mf)
        $was = $null
        if ($GpuCacheAdapter.ContainsKey($mf)) { $was = [string]$GpuCacheAdapter[$mf] }
        # caches another adapter wrote, or of unknown origin when the run asks for an adapter, go first
        if ($have.Count -gt 0 -and ((($null -ne $was) -and ($was -ne $adapter)) -or (($null -eq $was) -and ($adapter -ne "")))) {
            $whose = $(if ($null -eq $was) { "an unknown" } elseif ($was) { "the $was" } else { "the default" })
            foreach ($c in $have) {
                Remove-Item -LiteralPath $c.FullName
                $purged += $c.Name
                Say "$name purged $($c.Name) ($([int]($c.Length / 1MB)) MB): written under $whose adapter, the run asks for $(if ($adapter) { $adapter } else { 'the default' })"
            }
            $have = @()
        }
        $cacheWrite = ($have.Count -eq 0)
    }

    $gate = $(if ($Undisturbed) { "quiet" } elseif ($want) { Wait-Quiet -Engines } else { Wait-Quiet })   # -Undisturbed has just asked
    $counters = Get-ProcessorCounters
    $top = @(Get-TopProcesses)
    $before = [ordered]@{ quietGate = $gate; processorTimePercent = $counters.processorTimePercent
        idleTimePercent = $counters.idleTimePercent; cpuBusyPercent = Get-CpuBusyPercent; topProcesses = $top
        gpu = Get-GpuSample }
    # the wait for a quiet host can be long: the time may have passed in it
    $why = Get-StopReason
    if ($why) { throw "stopped before ${name}: $why" }
    $sinceGpuRead = [Diagnostics.Stopwatch]::StartNew()
    if ($want -or ($Undisturbed -and (Test-NeedsEngines $Launch))) { $before["gpuEnginePercent"] = Get-GpuEnginePercent }
    if ($gpuRow) { Start-Sleep -Seconds $AfterGpuReadSeconds }
    $gpuReadToStart = $null
    $applied = $null
    $prefGone = $null
    $cpu0 = $null
    $cpu1 = $null
    $t0 = $null
    $t1 = $null
    $limits = New-CpuLimits
    # -EngineQos alt: High QoS on the odd runs of the even rows and the even runs of the odd rows (row = the NN of rNN)
    $qosWanted = ($EngineQos -eq "on") -or (($EngineQos -eq "alt") -and ((($RowIndex + $RunIndex) % 2) -eq 1))
    $qos = [ordered]@{ mode = $EngineQos; state = "none" }
    try {
        if ($want) {
            Set-GpuPreference $tool $want
            $applied = Get-GpuPreference $tool
            Say "$name GpuPreference on the tool: $applied"
        }
        $cpu0 = Read-CpuCounters
        Add-CpuLimits $limits $cpu0
        $moved0 = Get-Moved
        $beside = [Diagnostics.Stopwatch]::StartNew()
        $were = $(try { Get-ProcessSeconds } catch { $null })
        $others = $null
        $memory = [ordered]@{ start = Get-FreeGiB; lowest = $null; reads = 0 }
        $memory.lowest = $memory.start
        $t0 = Get-Date
        $sw = [Diagnostics.Stopwatch]::StartNew()
        $start = $t0.ToString("o")
        if ($server) { $server.launchedAt = $t0 }
        Say "$name start: $envText$tool $argLine"
        $gpuReadToStart = [math]::Round($sinceGpuRead.Elapsed.TotalSeconds, 3)
        $shell = Start-Process -FilePath "$env:SystemRoot\System32\cmd.exe" -ArgumentList "/d /s /c `"$inner`"" `
            -WorkingDirectory (Split-Path $tool) -WindowStyle Hidden -PassThru
        $null = $shell.Handle   # keeps ExitCode readable after the exit

        $engine = Find-Engine $shell.Id (Split-Path $tool -Leaf)
        if ($qosWanted) {
            if ($engine) { $qos = Set-EngineQos $engine } else { $qos.state = "no-pid" }
        }
        $peak = [int64]0
        $engineCpu = $null      # the processor seconds of the engine's own process, over all its threads
        if ($engine) { try { $null = $engine.Handle } catch { } }   # held open, its times can be read after its end
        $timedOut = $false
        $gpuSamples = @()
        $gpuWindows = @()
        $engineStart = $null
        if ($engine) { try { $engineStart = [math]::Round(($engine.StartTime - $t0).TotalSeconds, 3) } catch { } }
        $sampleGpu = ($GpuSampleSeconds -gt 0) -and $gpuRow
        $nextGpu = [double]$GpuSampleSeconds
        $nextCpu = 5.0
        while (-not $shell.HasExited) {
            $free = Get-FreeGiB
            if ($null -ne $free) { $memory.reads++; if ($free -lt $memory.lowest) { $memory.lowest = $free } }
            if ($engine) {
                try {
                    $engine.Refresh()
                    if (-not $engine.HasExited -and $engine.PeakWorkingSet64 -gt $peak) { $peak = $engine.PeakWorkingSet64 }
                    $engineCpu = Get-EngineCpuSeconds $engine $engineCpu
                } catch { }
            }
            if ($sw.Elapsed.TotalSeconds -ge $nextCpu) {
                Add-CpuLimits $limits (Read-CpuCounters)
                $nextCpu += 5.0
            }
            if ($sampleGpu -and $sw.Elapsed.TotalSeconds -ge $nextGpu) {
                $readAt = $sw.Elapsed.TotalSeconds
                $read = Get-GpuSample
                $gpuSamples += "$([int]$readAt)s $read"
                $gpuWindows += , ([ordered]@{ startSeconds = [math]::Round($readAt, 3); endSeconds = [math]::Round($sw.Elapsed.TotalSeconds, 3) })
                $nextGpu += $GpuSampleSeconds
            }
            if ($server -and -not $serverDone -and (Step-ServerRun $server $TimeoutSeconds)) {
                # a server does not end by itself: the job ends it when the answers are in
                $serverDone = $true
                & "$env:SystemRoot\System32\taskkill.exe" /PID $shell.Id /T /F 2>&1 | Out-Null
            }
            if ($sw.Elapsed.TotalSeconds -ge $TimeoutSeconds) {
                $timedOut = $true
                Say "$name timed out after $TimeoutSeconds s"
                & "$env:SystemRoot\System32\taskkill.exe" /PID $shell.Id /T /F 2>&1 | Out-Null
                break
            }
            # a server that has loaded waits for its request: look often until it is sent, that wait is ours and not the engine's
            Start-Sleep -Milliseconds $(if ($server -and -not $server.client) { 50 } else { 500 })
        }
        $shell.WaitForExit()
        $elapsed = $sw.Elapsed.TotalSeconds
        if ($gpuRow -and $elapsed -ge $LongGpuSeconds) { $script:SinceLongGpu = [Diagnostics.Stopwatch]::StartNew() }
        $exit = $shell.ExitCode
        if ($engine) { $engineCpu = Get-EngineCpuSeconds $engine $engineCpu }
        $moved1 = Get-MovedSince $moved0
        try { $others = Get-OthersInside $name $were (Get-ProcessSeconds) $beside.Elapsed.TotalSeconds @($PID, $shell.Id, $(if ($engine) { $engine.Id })) }
        catch { Say "$name other programs inside it not read: $_" }
        $cpu1 = Read-CpuCounters
        Add-CpuLimits $limits $cpu1
        $t1 = Get-Date
    } finally {
        # an error in the loop above must not leave a server or its client behind
        if ($server) {
            if ($server.client -and -not $server.client.HasExited) { $server.client.Kill() }
            if ($shell -and -not $shell.HasExited) {
                & "$env:SystemRoot\System32\taskkill.exe" /PID $shell.Id /T /F 2>&1 | Out-Null
                $shell.WaitForExit()
            }
        }
        # the value outlives the process: off right after the run, whatever stopped it
        if ($want) {
            $prefGone = Remove-GpuPreference $tool
            Say "$name GpuPreference removed after the run: $(if ($prefGone) { 'none left' } else { 'STILL SET' })"
        }
    }

    foreach ($k in $saved.Keys) { [Environment]::SetEnvironmentVariable($k, $saved[$k], "Process") }
    if ($server) { Write-ServerLog $server $logPath $exit }
    $after = [ordered]@{ cpuBusyPercent = Get-CpuBusyPercent; topProcesses = @(Get-TopProcesses) }
    $ssh = Get-SshAccepted $t0 $t1
    if ($isGpu -and $Launch.modelFile) {
        $GpuCacheAdapter[[string]$Launch.modelFile] = $adapter
        Save-GpuCacheAdapter
    }

    $meta = [ordered]@{
            runnerForm            = 2   # this job names the bytes of every run's model file (modelSha256)
            modelSha256           = $modelSha
            exitCode              = $(if ($timedOut) { $null } else { [int]$exit })
            timedOut              = $timedOut
            start                 = $start
            elapsedSeconds        = [math]::Round($elapsed, 3)
            peakWorkingSetBytes   = $peak
            engineCpuSeconds      = $(if ($null -ne $engineCpu) { [math]::Round($engineCpu, 3) } else { $null })
            command               = "$envText$(Split-Path $tool -Leaf) $argLine"
            before                = $before
            after                 = $after
            gpuAfter              = Get-GpuSample
            gpuSamples            = $gpuSamples
            gpuSampleSeconds      = $GpuSampleSeconds
            gpuSampleWindows      = @($gpuWindows)
            engineStartSeconds    = $engineStart
            gpuReadToStartSeconds = $gpuReadToStart
            engineQos             = $qos
            gpuPreference         = $applied
            gpuPreferenceRemoved  = $prefGone
            gpuPreferenceLeftover = $leftover
            gpuCacheWrite         = $cacheWrite
            gpuCachePurge         = $purged
            sshConnections        = $ssh
            othersBeside          = $(if ($RepeatBesideOthers) { Read-OthersBeside $Launch $name $elapsed $before $after $others } else { $null })
            otherWork             = $moved1
            othersInside          = $others
            freeMemoryGiB         = $memory
            repeated              = @($Repeated[$name] | Where-Object { $_ })
            hostCpu               = Get-CpuDuringRun $cpu0 $cpu1 $limits
            server                = $(if ($server) { [ordered]@{ passes = $server.passes; port = $server.port; why = $server.why
                        readySeconds = $(if ($server.readyAt) { [math]::Round(($server.readyAt - $t0).TotalSeconds, 3) } else { $null })
                        passSeconds = @($server.seconds) } } else { $null })
        }
    if ($weights) {
        $meta.weightsBefore = $weightsBefore
        $meta.weightsAfter = Read-Weights $tool $weights
    }
    Write-Json $metaPath $meta
    $qosText = $qos.state
    if ($qos.Contains("engineStartToSetSeconds")) { $qosText += " $($qos.engineStartToSetSeconds) s after the engine started" }
    if ($qos.Contains("error")) { $qosText += " ($($qos.error))" }
    Say "$name exit=$exit timedOut=$timedOut elapsed=$([math]::Round($elapsed, 1)) peakMB=$([int]($peak / 1MB)) engineQos=$qosText"
    if ($want -and -not $prefGone) {
        throw "the GpuPreference value on $tool is still set after ${name}: every later run of the tool would take that GPU"
    }
}

# -Undisturbed: why the host cannot run this launch today (not-ready.json), "" when it can.
function Get-NotReady($Launch) {
    $path = Join-Path $JobDir "not-ready.json"
    if (-not (Test-Path $path)) { return "" }
    $lacks = Get-Content $path -Raw -Encoding UTF8 | ConvertFrom-Json
    foreach ($p in $lacks.tools.PSObject.Properties) { if ($p.Name -eq $Launch.tool) { return [string]$p.Value } }
    $files = @($Launch.args | ForEach-Object { [regex]::Match($_, '\{model:(?:@[^\\]+\\)?([^}]+)\}').Groups[1].Value }) + @($Launch.drafterFile)
    foreach ($p in $lacks.models.PSObject.Properties) { if ($p.Name -in $files) { return [string]$p.Value } }
    return ""
}

# -Undisturbed: "" when what is left of the time is enough, else why not. A launch may say what it takes (seconds, longest:
# with its pause) and which launches make one row with it (group): a row starts only when all of it can end by -StopAt, and
# a row that has started goes on as long as its next launch can.
function Get-TimeLack($X, $Runs) {
    if ($null -eq $stopTime -or -not $X.launch.seconds) { return "" }
    $own = @($Runs | Where-Object { $_.launch.group -eq $X.launch.group })
    $need = [double]$X.launch.longest
    if (-not @($own | Where-Object { $_.ran }).Count) { $need = ($own | ForEach-Object { [double]$_.launch.seconds } | Measure-Object -Sum).Sum }
    $need += Get-GpuRest $X.launch
    $left = ($stopTime - [DateTime]::UtcNow).TotalSeconds
    if ($need -le $left) { return "" }
    return "not enough time left: it takes $([math]::Ceiling($need / 60)) min, $([math]::Max(0, [math]::Floor($left / 60))) were left"
}

# ---- -RepeatBesideOthers: a run beside which other programs worked ----

# The launches of one row and phase share a key: r05-1-decode and r05-2-decode are r05-decode.
function Get-RowKey($Launch) { return ([string]$Launch.id) -replace '^([^-]+)-\d+-', '$1-' }

# "" when there is time to make this run once more at once, else why not: the runs that are still to come would not all end by
# -StopAt. -Reckless: a list whose times nobody knows has the time.
function Get-TimeForAnother($Launch, [string]$Name, [switch]$Reckless) {
    if ($null -eq $stopTime) { return "" }
    $need = [double]$TookSeconds[(Get-RowKey $Launch)]
    $afterGpu = $false       # the run before this one is a long one on a GPU: this one, on the processor, waits
    foreach ($x in @($runs | Where-Object { -not $_.ran -and -not $_.lacks -and $_.name -ne $Name })) {
        $takes = [double]$TookSeconds[(Get-RowKey $x.launch)]
        if (-not $takes) {
            $takes = [double]$x.launch.seconds
            $was = $Pace[[string]$x.launch.tool]
            if ($was) { $takes *= [math]::Max(1.0, $was.took / $was.planned) }
        }
        if (-not $takes) { return $(if ($Reckless) { "" } else { "nobody knows what the rest of the list takes" }) }
        $need += $takes
        if ($afterGpu -and (Test-OnProcessor $x.launch)) { $need += $AfterLongGpuSeconds }
        $afterGpu = (Test-OnGpu $x.launch) -and $takes - $BetweenRunsSeconds - 15 -ge $LongGpuSeconds
    }
    $left = ($stopTime - [DateTime]::UtcNow).TotalSeconds
    if ($need -le $left) { return "" }
    return "the rest of the list and one more take $([math]::Ceiling($need / 60)) min, $([math]::Max(0, [math]::Floor($left / 60))) are left"
}

# The reason a record gives: beside the run when that line was crossed, else inside it.
function Get-OthersWords($Beside, $Inside) {
    $most = [math]::Max([double]$Beside.beforeCores, [double]$Beside.afterCores)
    if ($most -ge [double]$Beside.line) { return "other programs at $most of a core beside it" }
    return "other programs at $([double]$Inside.cores) cores inside it"
}

# What other programs used of the CPU right before, right after and inside a run, and whether the run is made again for it.
function Get-OthersBeside($Launch, [string]$Name, [double]$Elapsed, $Before, $After, $Inside) {
    $takes = $Elapsed + $BetweenRunsSeconds + 15     # 15: the look for a quiet host and the reads (windows_week.py BESIDE_ENGINE)
    $TookSeconds[(Get-RowKey $Launch)] = $takes
    if ($Launch.seconds) {
        $tool = [string]$Launch.tool
        if (-not $Pace[$tool]) { $Pace[$tool] = @{ took = 0.0; planned = 0.0 } }
        $Pace[$tool].took += $takes
        $Pace[$tool].planned += [double]$Launch.seconds
    }
    $onCpu = Test-OnProcessor $Launch
    $out = [ordered]@{ line = $(if ($onCpu) { 0.5 } else { 1.0 }); beforeCores = 0.0; afterCores = 0.0
        insideLine = $(if ($onCpu) { 0.6 } else { 2.0 }); over = $false }
    foreach ($side in @(@("beforeCores", $Before), @("afterCores", $After))) {
        $sum = 0.0
        foreach ($p in @($side[1].topProcesses)) { if ($p -and $p -notmatch '^(powershell|pwsh) ') { $sum += [double](([string]$p -split " ")[-1]) } }
        $out[$side[0]] = [math]::Round($sum, 2)
    }
    $within = $null -ne $Inside -and [double]$Inside.cores -ge $out.insideLine
    if ([math]::Max($out.beforeCores, $out.afterCores) -lt $out.line -and -not $within) { return $out }
    $out.over = $true
    $made = 1 + @($Repeated[$Name] | Where-Object { $_ }).Count
    $lack = $(if ($made -gt $Repeats) { "it was made $made times" } else { Get-TimeForAnother $Launch $Name })
    $out["again"] = -not $lack
    if ($lack) {
        $out["notAgain"] = $lack
        Say "$Name stays, with $(Get-OthersWords $out $Inside): $lack"
    }
    return $out
}

# The same, and an error in it ends no list: the run then counts as in a list without -RepeatBesideOthers.
function Read-OthersBeside($Launch, [string]$Name, [double]$Elapsed, $Before, $After, $Inside) {
    try { return Get-OthersBeside $Launch $Name $Elapsed $Before $After $Inside }
    catch { Say "$Name other programs beside it not looked at: $_"; return $null }
}

# A run that was moved aside only for other programs beside it, or only for the caches it built, and whose new one did not come
# about, comes back: a row with it has its number, a row without it has nothing. One beside other programs counts, and othersBeside
# says what worked there; one that built the caches is in no number, so it comes back only where there is none of the first kind.
# -> whether there was one
function Restore-Aside([string]$Name, [string]$Why) {
    try {
        $was = @($Repeated[$Name] | Where-Object { $_ -and $_.why -notlike "*, *" })
        $old = @(@($was | Where-Object { $_.why -like "it built *" }) + @($was | Where-Object { $_.why -like "other programs at *" })) | Select-Object -Last 1
        if (-not $old -or (Test-Path (Join-Path $LogDir "$Name.json"))) { return $false }
        $from = Join-Path $LogDir ($old.log -replace '\.log$', '')
        $words = ConvertTo-Json "the new one did not come about: $Why"
        $text = [regex]::Replace([IO.File]::ReadAllText("$from.json"), '("again":\s*)true', { param($m) "$($m.Groups[1].Value)false,`n                          `"notAgain`":  $words" })
        Move-Item "$from.log" (Join-Path $LogDir "$Name.log")
        Write-Utf8 (Join-Path $LogDir "$Name.json") $text
        Remove-Item "$from.json"
        Say "$Name is back, $(if ($old.why -like 'it built *') { 'with the caches it built' } else { 'with other programs beside it' }): no better one came about ($Why)"
        return $true
    } catch { Say "$Name does not come back: $_"; return $false }
}

# -Undisturbed: what disturbed the run of this name, "" for nothing.
function Get-Disturbance($Launch, [string]$Name) {
    $m = Get-Content (Join-Path $LogDir "$Name.json") -Raw -Encoding UTF8 | ConvertFrom-Json
    $why = @()
    # the run that builds the caches is in no number: a row makes one more for it, not two. Without caches now a new one would build them too
    if ($m.gpuCacheWrite -and $Name -notlike "*_run1" -and @(Get-GpuCaches ([string]$Launch.modelFile)).Count) { $why += "it built the model's GPU caches" }
    $n = [int]$m.sshConnections.accepted
    if ($n -gt 0) { $why += "$n SSH connection$(if ($n -gt 1) { 's' }) inside it" }
    $why += @(Get-MovedWork $m.otherWork ([double]$m.elapsedSeconds) 0.3 10 | ForEach-Object { "$_ inside it" })
    $low = $m.freeMemoryGiB.lowest
    if ($null -ne $low -and [double]$low -lt $MemoryFloorGiB) { $why += "free memory down to $low GiB inside it" }
    if (@(@($m.before.topProcesses) + @($m.after.topProcesses) | Where-Object { $_ -like "SearchIndexer *" }).Count) { $why += "Windows' search indexer beside it" }
    $cores = $m.othersInside.cores
    if ($OthersCoresLimit -gt 0 -and $null -ne $cores -and [double]$cores -ge $OthersCoresLimit) {
        $why += "other programs used $cores cores inside it"
    }
    if ($m.othersBeside.again) { $why += Get-OthersWords $m.othersBeside $m.othersInside }
    return ($why -join ", ")
}

# -Undisturbed: Get-StopReason in the words of a row left out.
function Get-LeftReason { return $(if ((Get-StopReason) -like "the time of -StopAt*") { "the time was up" } else { Get-StopReason }) }

# -Undisturbed: one run -> "" when its final attempt is on disk, else why there is none. -Last: the list is through,
# and the run waits for Windows' own work as long as -WindowsWaitMinutes leaves.
function Invoke-Undisturbed($Launch, [int]$RowIndex, [int]$RunIndex, [int]$TimeoutSeconds, [switch]$Last) {
    $name = "$($Launch.id)_run$RunIndex"
    if (Test-Path (Join-Path $LogDir "$name.json")) { Say "$name kept from an earlier start"; return "" }
    $why = ""
    for ($try = 0; $try -le $Repeats; $try++) {
        Wait-GpuRest $Launch $name
        if (Get-StopReason) { return $(if ($why) { $why } else { Get-LeftReason }) }
        $minutes = $(if ($Last) { [math]::Max(0.0, $WindowsWaitMinutes - $WindowsWaited.Elapsed.TotalMinutes) } else { 0 })
        if ($Last) { $WindowsWaited.Start() }
        $busy = Wait-Alone -Engines:(Test-NeedsEngines $Launch) -Minutes $minutes
        $WindowsWaited.Stop()
        if ($busy) { return $busy }
        try {
            Invoke-Run $Launch $RowIndex $RunIndex $TimeoutSeconds | Out-Null   # what it might print is no return value
        } catch {
            # the time passed, or job.stop came, while the run waited for a quiet host: this run is left out, the list ends as planned
            if ((Get-StopReason) -and "$_" -like "stopped before *") { return $(if ($why) { $why } else { Get-LeftReason }) }
            throw
        }
        $why = Get-Disturbance $Launch $name
        Start-Sleep -Seconds $BetweenRunsSeconds
        if (-not $why) { return "" }
        $aside = Join-Path $LogDir "disturbed"
        New-Item -ItemType Directory -Force $aside | Out-Null
        $n = 1
        while (Test-Path (Join-Path $aside "$name-$n.json")) { $n++ }
        $m = Get-Content (Join-Path $LogDir "$name.json") -Raw -Encoding UTF8 | ConvertFrom-Json
        foreach ($end in "json", "log") {
            if (Test-Path (Join-Path $LogDir "$name.$end")) { Move-Item (Join-Path $LogDir "$name.$end") (Join-Path $aside "$name-$n.$end") }
        }
        $Repeated[$name] = @($Repeated[$name] | Where-Object { $_ }) + [ordered]@{ why = $why; start = [string]$m.start; exitCode = $m.exitCode; log = "disturbed/$name-$n.log" }
        Say "$name disturbed: $why (kept as disturbed\$name-$n)"
        if ($RepeatBesideOthers -and -not $m.othersBeside.again -and $try -lt $Repeats) {
            $lack = $(try { Get-TimeForAnother $Launch $name -Reckless } catch { "" })
            if ($lack) { Say "$name is not made again at once: $lack"; return $why }
        }
    }
    return $why
}

New-Item -ItemType Directory -Force $LogDir | Out-Null
$donePath = Join-Path $LogDir "job.done"
Remove-Item $donePath, (Join-Path $LogDir "job.stop") -ErrorAction SilentlyContinue
$failure = $null
$folders = @()
$cleanWeights = $false
try {
    $job = Get-Content (Join-Path $JobDir "job.json") -Raw -Encoding UTF8 | ConvertFrom-Json
    $stopTime = Get-StopTime
    Wait-Busy
    Say "job $($job.campaign): $(@($job.launches).Count) launches"
    if ($null -ne $stopTime) { Say "no run starts at or after $StopAt (-StopAt)" }
    Say $(if ($GpuSampleSeconds -gt 0) { "GPU reads while a GPU run's engine runs: one every $GpuSampleSeconds s" } else { "GPU reads while a GPU run's engine runs: none (-GpuSampleSeconds 0)" })
    Initialize-EngineQos
    Say $(switch ($EngineQos) {
            "on" { "engine QoS: High QoS on every run's engine process (-EngineQos on)" }
            "off" { "engine QoS: nothing set (-EngineQos off)" }
            "alt" { "engine QoS: High QoS on the odd runs of the even rows and the even runs of the odd rows (-EngineQos alt)" } })
    if ($EngineQosError) { Say "engine QoS: the call's type did not compile, each run that asks for it says error: $EngineQosError" }
    Write-Json (Join-Path $LogDir "host.json") (Get-HostFacts)
    $cpuLoad = [Diagnostics.Stopwatch]::StartNew()
    if ($null -eq (Read-CpuCounters)) { Say "Processor Information counters not read: $CpuReadError (each run's hostCpu carries the reason)" }
    else { Say "Processor Information counters loaded in $([int]$cpuLoad.Elapsed.TotalMilliseconds) ms (the job's first read)" }
    if ($PurgeEngineCaches -or $job.cpuWeights) { . (Join-Path $JobDir 'package_cache.ps1') }
    if ($PurgeEngineCaches) {
        foreach ($file in @(Get-EngineCaches $ModelDir $job)) {
            Say "purged $($file.Name) ($([int]($file.Length / 1MB)) MB)"
            Remove-Item -LiteralPath $file.FullName
        }
    }
    $leftOut = @{ runs = @() }
    $original = @($job.launches)
    if ($job.cpuWeights) {
        if ($PurgeEngineCaches) { Clear-PackageWeights $JobDir $job }
        $cleanWeights = $true
        $room = Initialize-PackageWeights $JobDir $job $MinFreeDiskGiB -Resume:(-not $PurgeEngineCaches) -CheckReady:$Undisturbed
        $leftOut.weights = $room
        foreach ($launch in $job.launches) {
            $why = $room.refused[$launch.id]
            if (-not $why) { continue }
            $first = if ($launch.firstRun) { [int]$launch.firstRun } else { 1 }
            for ($k = $first; $k -lt $first + $launch.runs; $k++) {
                $leftOut.runs += @{ name = "$($launch.id)_run$k"; why = $why }
            }
        }
        # A forced stop can prevent the final write. A resume replaces the earlier decisions here.
        Write-Json (Join-Path $LogDir "left-out.json") $leftOut
        $job.launches = @($job.launches | Where-Object { -not $room.refused[$_.id] })
        if (-not $job.launches.Count) { throw "No launch has room for its CPU weights" }
    }
    $state = Join-Path $LogDir "gpu-caches.json"
    if (Test-Path $state) {
        # a resumed job: which adapter wrote which model's GPU caches before it stopped
        $o = Get-Content $state -Raw -Encoding UTF8 | ConvertFrom-Json
        foreach ($p in $o.PSObject.Properties) { $GpuCacheAdapter[$p.Name] = [string]$p.Value }
        Say "GPU caches by adapter from the earlier start: $((Get-Content $state -Raw) -replace '\s+', ' ')"
    }
    $folders = @($job.models | Where-Object { $_.link } | ForEach-Object { Split-Path (Join-Path $ModelDir $_.name) } | Select-Object -Unique)
    if ($PurgeEngineCaches) { foreach ($f in $folders) { if (Test-Path $f) { Remove-Item -LiteralPath $f -Recurse -Force } } }
    foreach ($model in @($job.models)) {
        if ($Undisturbed -and (Get-NotReady @{ tool = ""; args = @("{model:$($model.name)}") })) { continue }
        $p = Join-Path $ModelDir $model.name
        if ($model.link -and -not (Test-Path $p)) {
            # the same bytes under a folder of this release's own, where its caches stay apart; gone at the job's end
            $null = New-Item -ItemType Directory -Force (Split-Path $p)
            $null = New-Item -ItemType HardLink -Path $p -Value (Join-Path $ModelDir $model.link)
        }
        if (-not (Test-Path $p)) { throw "model file $p is not on this host" }
        if ((Get-Item $p).Length -ne [int64]$model.bytes) { throw "model file $p is not $($model.bytes) bytes" }
    }
    # every model file's sha256 before the first run, so that no run waits behind the reading of a large file
    foreach ($model in @($job.models)) { $null = Get-ModelShas $model.name }
    $runs = @()
    foreach ($step in (Get-RunOrder @($job.launches))) {
        $launch = @($job.launches)[$step.row]
        $r = $step.run + $(if ($launch.firstRun) { [int]$launch.firstRun - 1 } else { 0 })
        $runs += [pscustomobject]@{ launch = $launch; row = [array]::IndexOf($original, $launch); run = $r; name = "$($launch.id)_run$r"; why = ""; ran = $false
            lacks = $(if ($Undisturbed) { Get-NotReady $launch } else { "" }) }
    }
    foreach ($x in $runs) {
        if ($x.lacks) { $x.why = $x.lacks; continue }
        if (-not $Undisturbed) {
            $why = Get-StopReason
            if ($why) { throw "stopped before $($x.name): $why" }
        }
        Wait-Busy
        if ($Undisturbed) {
            $x.why = Get-TimeLack $x $runs
            if (-not $x.why) { $x.why = Invoke-Undisturbed $x.launch $x.row $x.run ([int]$job.runTimeoutSeconds); $x.ran = -not $x.why }
            if ($x.why) { Say "$($x.name) put off: $($x.why)" }
        } else {
            Wait-GpuRest $x.launch $x.name
            Invoke-Run $x.launch $x.row $x.run ([int]$job.runTimeoutSeconds)
            Start-Sleep -Seconds $BetweenRunsSeconds
        }
    }
    foreach ($x in @($runs | Where-Object { $_.why -and -not $_.lacks })) {
        Wait-Busy
        $x.why = Get-TimeLack $x $runs
        if (-not $x.why) { $x.why = Invoke-Undisturbed $x.launch $x.row $x.run ([int]$job.runTimeoutSeconds) -Last; $x.ran = -not $x.why }
        if ($x.why -and (Restore-Aside $x.name $x.why)) { $x.why = ""; $x.ran = $true }
        if ($x.why) { Say "$($x.name) left out: $($x.why)" }
    }
    if ($Undisturbed) {
        # an object, so that one run is a list too: PowerShell 5.1 writes a list of one as the item alone
        $leftOut.runs += @($runs | Where-Object { $_.why } | ForEach-Object { [ordered]@{ name = $_.name; why = $_.why } })
        Write-Json (Join-Path $LogDir "left-out.json") $leftOut
    }
} catch {
    $failure = "$_"
    Say "job failed: $failure"
} finally {
    if ($cleanWeights) {
        try { Clear-PackageWeights $JobDir $job } catch {
            Say "CPU weight cache cleanup failed: $_"
            if (-not $failure) { $failure = "CPU weight cache cleanup failed: $_" }
        }
    }
    try {
        # the caches a run on a chosen adapter wrote, so that no later job reads them on another GPU, and no value
        # left on the tool, whatever stopped the job
        foreach ($mf in @($GpuCacheAdapter.Keys)) {
            if ($GpuCacheAdapter[$mf]) {
                foreach ($c in @(Get-GpuCaches $mf)) {
                    Remove-Item -LiteralPath $c.FullName
                    Say "purged $($c.Name) at the end: written under the $($GpuCacheAdapter[$mf]) adapter"
                }
                $GpuCacheAdapter.Remove($mf)
                Save-GpuCacheAdapter
            }
        }
        foreach ($folder in $folders) {
            if (Test-Path $folder) { Remove-Item -LiteralPath $folder -Recurse -Force }
        }
        foreach ($litert in @("litert") + @($job.launches | ForEach-Object { [string]$_.tool } | Where-Object { $_ -like "litert@*" }) | Select-Object -Unique) {
            $litert = Join-Path (Get-ToolDir $litert) $LitertExe
            if ($null -eq (Get-GpuPreference $litert)) { continue }
            $gone = Remove-GpuPreference $litert
            Say "a GpuPreference value was on the tool at the end: $(if ($gone) { 'removed' } else { 'STILL SET' })"
            if (-not $gone -and -not $failure) { $failure = "the GpuPreference value on $litert could not be removed" }
        }
    } catch {
        Say "end of the job: $_"
        if (-not $failure) { $failure = "end of the job: $_" }
    }
    Clear-Busy
    Write-Utf8 $donePath $(if ($failure) { "FAILED $failure" } else { "OK" })
}
