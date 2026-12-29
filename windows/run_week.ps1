<#
Runs a week's lists on this Windows host alone: decides whether the host is free and quiet, marks it as taken, runs
run_job.ps1 once per list, and leaves no mark behind. The machine that sent the week is not needed while it runs
(scripts/windows_week.py sends it, and fetches the folder when it is over). Windows PowerShell 5.1.

  powershell -NoProfile -ExecutionPolicy Bypass -File <week>\run_week.ps1 -WeekDir <week> -Do start|run|guard|look

<week> holds week.json, this script, the run_job.ps1 the lists run with, and jobs\<invocation>\ (job.json, prompts). It
gets logs\<invocation>\ (run_job.ps1's), model-sha256.json (each model file's, read here), job.log and, last, job.done: OK, NOTFREE <why> (nothing ran), STOPPED <why> or
FAILED <why>.

week.json: label (this bench's name on a shared host), engineDir, modelDir, deviceModel, litertDir; startBy, stopAt (last start) and releaseAt (return the PC)
(UTC, yyyy-MM-ddTHH:mm:ssZ); parts: tag, invocation, options (run_job.ps1's, for that list); engines (tool, dir, files:
name -> sha256, zips: url, size, sha256) and models (name, bytes, sha256, url): what the lists need; filesOnly: these are
read and fetched, not-ready.json reports missing files and space for CPU weights, and no list runs; nothing is timed, so the host counts as free
when nobody else's mark is there, whatever computes on it. What tells whether
the host is free: busyFile and activeDir (where whoever uses the host says so; "" = no such place), markMaxAgeMinutes
(an older mark is nobody's), minFreeMemoryGiB (before the lists and, by the lists' options, before each run), minFreeCommitGiB (what Windows can still promise to a program: an engine
does not load without it, however much memory is free), minFreeDiskGiB, wslDistro and wslBusyPercent (a Linux on the host in
which other programs compute), quietCpuPercent and quietGpuMiB (as run_job.ps1's); pollSeconds, settleSeconds, renewMinutes.
maxDownloadMBps limits engine and model downloads in MB/s (1 MB = 1,000,000 bytes, default 0 for no limit).

  start  Starts run as a process that does not belong to the SSH session, once: with job.log there it was started
         before. When it was and has ended without its job.done (the host restarted, which ends guard too), it does what
         guard does. Prints STARTED, RUNNING or CLOSED <job.done>.
  run    Waits until the host is free and quiet, until startBy at the latest. Free: no mark of another, memory enough,
         the Linux idle, CPU and NVIDIA GPU idle. (Windows' own work, the NPU and the integrated GPU are each run's own
         question, run_job.ps1 -Undisturbed.) Then it sets its marks, looks once more after settleSeconds, in case
         another program took the host at the same moment, fetches an engine or a model file the host lacks, and runs the lists
         in order. No run starts at or after stopAt. A file stop.txt in <week> ends it.
  guard  Started by run beside itself: waits for that process to end. When it ended without its job.done (it was
         killed), the guard ends what it left running and takes the marks away.
  look   Says whether the host is free now, and what each reading was. Sets nothing.

wslDropCache: that Linux keeps the files it read in memory, and Windows counts that as used. When it computes nothing and no
mark of another is there, run lets it give them back: when memory is short, and once more when the marks are set. Its
programs go on.

The marks are busyFile, activeDir\<label>.txt and wslMark (a file in that Linux, for whatever there heeds it). Each
starts with the label. Only one week runs at a time (a mutex that ends with its process), so a mark with our label that no
running week holds is a leftover, and the next start removes it.
#>
param(
    [Parameter(Mandatory = $true)][string]$WeekDir,
    [Parameter(Mandatory = $true)][ValidateSet("start", "run", "guard", "look")][string]$Do,
    [int]$DriverPid = 0
)

$ErrorActionPreference = "Stop"
$week = Get-Content -LiteralPath (Join-Path $WeekDir "week.json") -Raw -Encoding UTF8 | ConvertFrom-Json
$Runner = Join-Path $WeekDir "run_job.ps1"
$LogPath = Join-Path $WeekDir "job.log"
$DonePath = Join-Path $WeekDir "job.done"
$StopPath = Join-Path $WeekDir "stop.txt"
$PowerShell = (Get-Process -Id $PID).Path
$Mutex = $null
$Another = "NOTFREE another week is running on this host"

# What a quiet host is, is the job's rule: its own functions, read out of its script.
$GpuPrefKey = "Software\Microsoft\DirectX\UserGpuPreferences"
$ast = [Management.Automation.Language.Parser]::ParseFile($Runner, [ref]$null, [ref]$null)
foreach ($f in $ast.FindAll({ $args[0] -is [Management.Automation.Language.FunctionDefinitionAst] }, $false)) {
    if ($f.Name -in "Get-CpuBusyPercent", "Get-GpuMemoryMiB", "Get-GpuEnginePercent", "Get-GpuEngineUsers", "Get-PublicName", "Get-GpuPreference", "Remove-GpuPreference") {
        . ([scriptblock]::Create($f.Extent.Text))
    }
}

function Write-Utf8([string]$Path, [string]$Text) {
    [IO.File]::WriteAllText($Path, $Text, (New-Object Text.UTF8Encoding($false)))
}

function Say([string]$Text) {
    $line = "[{0}] {1}" -f (Get-Date -Format o), $Text
    # A full disk or a locked log must not interrupt cleanup.
    try { [IO.File]::AppendAllText($LogPath, "$line`r`n", (New-Object Text.UTF8Encoding($false))) }
    catch { Write-Warning "Could not write the week log: $_" }
}

# PowerShell 7 reads such a text in a JSON file as a time already, 5.1 as text
function Get-Utc($Value) {
    if ($Value -is [DateTime]) { return $Value.ToUniversalTime() }
    return [DateTime]::ParseExact($Value, "yyyy-MM-dd'T'HH:mm:ss'Z'", [Globalization.CultureInfo]::InvariantCulture,
        [Globalization.DateTimeStyles]"AssumeUniversal, AdjustToUniversal")
}

# ---------------------------------------------------------------- the marks

function Enter-Only {
    $script:Mutex = New-Object Threading.Mutex($false, "Global\$($week.label)-week")
    try { return $Mutex.WaitOne(0) } catch [Threading.AbandonedMutexException] { return $true }
}

function Read-Text([string]$Path) {
    try { return [IO.File]::ReadAllText($Path).Trim() } catch { return "" }
}

function Test-Own([string]$Path) {
    return (Read-Text $Path).StartsWith("$($week.label) ")
}

function Get-MarkText {
    $until = (Get-Utc $week.stopAt).ToLocalTime().ToString("HH:mm")
    return "$($week.label) $(Get-Date -Format o) timing: the weekly lists on the CPU, the GPUs and the NPU until $until, pid $PID"
}

function Get-MarkPaths {
    if ($week.busyFile) { [string]$week.busyFile }
    if ($week.activeDir) { Join-Path $week.activeDir "$($week.label).txt" }
}

# The marks that other programs set and that still hold: "<file>: <its text>" each.
function Get-OtherMarks {
    $files = @()
    if ($week.busyFile -and (Test-Path -LiteralPath $week.busyFile)) { $files += Get-Item -LiteralPath $week.busyFile }
    if ($week.activeDir -and (Test-Path -LiteralPath $week.activeDir)) {
        $files += @(Get-ChildItem -LiteralPath $week.activeDir -File | Where-Object { $_.Extension -eq ".txt" })
    }
    foreach ($f in $files) {
        if (Test-Own $f.FullName) { continue }
        if (((Get-Date) - $f.LastWriteTime).TotalMinutes -ge [double]$week.markMaxAgeMinutes) { continue }
        "$($f.Name): $((Read-Text $f.FullName) -replace '\s+', ' ')"
    }
}

# A native tool's stderr, redirected, ends a script under Stop in Windows PowerShell 5.1: Continue in these functions.
function Invoke-Wsl([string]$Command) {
    $ErrorActionPreference = "Continue"
    return @(& wsl.exe -d $week.wslDistro -e sh -c $Command 2>$null)
}

# "runs", "off", or "unknown": its virtual machine is there and the list does not name it.
function Get-WslState {
    $ErrorActionPreference = "Continue"
    if (-not $week.wslDistro) { return "off" }
    # wsl.exe prints its own lists in UTF-16, which arrives here with a NUL after each letter
    $names = @(& wsl.exe --list --running --quiet 2>$null | ForEach-Object { ($_ -replace "`0", "").Trim() })
    if ($names -contains $week.wslDistro) { return "runs" }
    if (@(Get-CimInstance Win32_Process -Filter "Name LIKE 'vmmem%'").Count) { return "unknown" }
    return "off"
}

# -> $false when another program took the busy file first. Only one can create it; a mark too old to mean anything goes first.
function Set-Marks {
    $text = Get-MarkText
    if ($week.busyFile) {
        if (Test-Path -LiteralPath $week.busyFile) {
            Say "an old marker is taken over: $(Read-Text $week.busyFile)"
            Remove-Item -LiteralPath $week.busyFile -Force
        }
        try {
            $file = [IO.File]::Open($week.busyFile, "CreateNew", "Write", "Read")
            try { $bytes = [Text.Encoding]::ASCII.GetBytes($text); $file.Write($bytes, 0, $bytes.Length) } finally { $file.Close() }
        } catch { return $false }
    }
    if ($week.activeDir) { Write-Utf8 (Join-Path $week.activeDir "$($week.label).txt") $text }
    if ($week.wslMark -and (Get-WslState) -eq "runs") { $null = Invoke-Wsl "test -e $($week.wslMark) || echo $($week.label) > $($week.wslMark)" }
    return $true
}

# Written again while the lists run, so that no reader takes them for old. One that another replaced stays the other's.
function Update-Marks {
    foreach ($path in Get-MarkPaths) {
        if ((Test-Path -LiteralPath $path) -and -not (Test-Own $path)) { Say "$path is another's now: $(Read-Text $path)"; continue }
        Write-Utf8 $path (Get-MarkText)
    }
}

function Clear-Marks {
    foreach ($path in Get-MarkPaths) {
        if ((Test-Path -LiteralPath $path) -and (Test-Own $path)) { Remove-Item -LiteralPath $path -Force; Say "mark removed: $path" }
    }
    if ($week.wslMark -and (Get-WslState) -eq "runs") { $null = Invoke-Wsl "grep -qsx $($week.label) $($week.wslMark) && rm -f $($week.wslMark)" }
}

# ---------------------------------------------------------------- free and quiet

# The share of its processors that Linux used over three seconds, in percent; 0 when it is not running, 100 when that
# cannot be read.
function Get-WslPercent {
    $state = Get-WslState
    if ($state -eq "off") { return 0 }
    if ($state -eq "unknown") { return 100 }
    $reads = @(Invoke-Wsl "head -n1 /proc/stat; sleep 3; head -n1 /proc/stat" | Where-Object { $_ -match "^cpu " })
    if ($reads.Count -ne 2) { return 100 }
    $a = @(($reads[0] -split "\s+")[1..8] | ForEach-Object { [double]$_ })
    $b = @(($reads[1] -split "\s+")[1..8] | ForEach-Object { [double]$_ })
    $all = 0.0
    for ($i = 0; $i -lt 8; $i++) { $all += $b[$i] - $a[$i] }
    if ($all -le 0) { return 100 }
    return [math]::Round(100 * (1 - ($b[3] - $a[3] + $b[4] - $a[4]) / $all), 1)   # 3 idle, 4 waiting for a disk
}

# Windows' own two numbers: the memory that is free, and what is left of its commit limit.
function Get-FreeMemoryGiB {
    $os = Get-CimInstance Win32_OperatingSystem
    return [math]::Round($os.FreePhysicalMemory / 1MB, 1), [math]::Round($os.FreeVirtualMemory / 1MB, 1)
}

function Get-MemoryLack {
    $free, $commit = Get-FreeMemoryGiB
    if ($free -lt [double]$week.minFreeMemoryGiB) { return "memory: $free GiB free, $($week.minFreeMemoryGiB) needed" }
    if ($commit -lt [double]$week.minFreeCommitGiB) { return "commit memory: $commit GiB free, $($week.minFreeCommitGiB) needed" }
    return ""
}

function Clear-WslCache {
    if (-not $week.wslDropCache -or (Get-WslState) -ne "runs") { return }
    $before = Get-FreeMemoryGiB
    $ErrorActionPreference = "Continue"
    & wsl.exe -d $week.wslDistro -u root -e sh -c "sync; echo 3 > /proc/sys/vm/drop_caches; echo 1 > /proc/sys/vm/compact_memory" 2>$null | Out-Null
    Start-Sleep -Seconds ([int]$week.settleSeconds)      # Windows has it back only after a while
    $after = Get-FreeMemoryGiB
    Say "the Linux on it gave back its file cache: memory $($before[0]) -> $($after[0]) GiB free, commit $($before[1]) -> $($after[1])"
}

# "" when the host is free and quiet, else why not; with -Notes each reading as a line before that.
function Get-NotFree([switch]$Notes) {
    $why = @()
    $marks = @(Get-OtherMarks)
    if ($marks.Count) { $why += "taken: $($marks -join '; ')" }
    $taken = $why -join "; "
    if ($week.filesOnly -and -not $Notes) { return $taken }
    if (-not $why.Count -or $Notes) {
        $linux = Get-WslPercent
        if ($Notes) { "the Linux on it: $linux % of its processors" }
        if ($linux -ge [double]$week.wslBusyPercent) { $why += "the Linux on it is busy: $linux % of its processors" }
    }
    if (-not $why.Count -or $Notes) {
        if ($Notes) { $free, $commit = Get-FreeMemoryGiB; "memory: $free GiB free, commit memory: $commit GiB free" }
        $lack = Get-MemoryLack
        if ($lack -and -not $Notes) { Clear-WslCache; $lack = Get-MemoryLack }
        if ($lack) { $why += $lack }
    }
    if (-not $why.Count -or $Notes) {
        $cpu = (@(1..3 | ForEach-Object { Get-CpuBusyPercent }) | Measure-Object -Maximum).Maximum
        $gpu = Get-GpuMemoryMiB
        if ($Notes) { "processors: $cpu %; NVIDIA memory: $gpu MiB; GPU and NPU engines: $(Get-GpuEnginePercent) % ($(Get-GpuEngineUsers))" }
        if ($null -eq $cpu -or $cpu -ge [double]$week.quietCpuPercent) { $why += "not quiet: processors at $cpu %" }
        if ($gpu -ge [double]$week.quietGpuMiB) { $why += "not quiet: $gpu MiB of the NVIDIA memory in use" }
    }
    if ($week.filesOnly) { return $taken }
    return ($why -join "; ")
}

# -> "" with the marks set, or why the host never was free until startBy
function Wait-Free {
    $startBy = Get-Utc $week.startBy
    $last = ""
    while ($true) {
        $why = Get-NotFree
        if (-not $why) {
            if ([DateTime]::UtcNow -ge $startBy) { return "the time was up" }
            if (Set-Marks) {
                if (-not $week.filesOnly) {
                    Clear-WslCache
                    Start-Sleep -Seconds ([int]$week.settleSeconds)
                }
                $why = Get-NotFree
                if (-not $why -and [DateTime]::UtcNow -ge $startBy) { $why = "the time was up" }
                if (-not $why) { return "" }
                Clear-Marks
            } else { $why = "taken: another set the marker first" }
        }
        if ($why -ne $last) { Say "waiting for the host: $why"; $last = $why }
        if ([DateTime]::UtcNow -ge $startBy) { return $why }
        if (Test-Path -LiteralPath $StopPath) { return "stop.txt was there" }
        if ($week.filesOnly) {
            try { Wait-FileSeconds $week.pollSeconds } catch { return "$_" }
        } else { Start-Sleep -Seconds ([int]$week.pollSeconds) }
    }
}

# ---------------------------------------------------------------- what the lists need

function Assert-FileTime([long]$Bytes = 0) {
    if (Test-Path -LiteralPath $StopPath) { throw "stop.txt was there" }
    $left = ($fileEnd - [DateTime]::UtcNow).TotalSeconds
    if ($left -le 0) { throw "the time was up" }
    # Avoid starting a read that is unlikely to fit even at 150 MiB/s.
    if ($week.filesOnly -and $Bytes -gt $left * 150MB) { throw "too little time left to read $Bytes bytes" }
}

function Wait-FileSeconds([int]$Seconds) {
    for ($s = 0; $s -lt $Seconds; $s++) {
        Assert-FileTime
        Start-Sleep -Seconds 1
    }
}

function Get-FileSha([string]$Path) {
    $length = (Get-Item -LiteralPath $Path).Length
    Assert-FileTime $length
    if ($length -le 4MB) { return (Get-FileHash -Algorithm SHA256 -LiteralPath $Path).Hash }
    # A large file can take longer than the morning waits for the evening to stop.
    $buffer = New-Object byte[] 4MB
    $hash = [Security.Cryptography.SHA256]::Create()
    try {
        $stream = [IO.File]::OpenRead($Path)
        try {
            while (($n = $stream.Read($buffer, 0, $buffer.Length)) -gt 0) {
                Assert-FileTime
                $null = $hash.TransformBlock($buffer, 0, $n, $buffer, 0)
            }
            $null = $hash.TransformFinalBlock($buffer, 0, 0)
            return [BitConverter]::ToString($hash.Hash).Replace("-", "")
        } finally { $stream.Dispose() }
    } finally { $hash.Dispose() }
}

# The names in $Files (name -> sha256) that $Dir lacks or holds with another sha256.
function Get-WrongFiles([string]$Dir, $Files) {
    foreach ($p in $Files.PSObject.Properties) {
        Assert-FileTime
        $path = Join-Path $Dir $p.Name
        if (-not (Test-Path -LiteralPath $path) -or (Get-FileSha $path) -ne $p.Value) { $p.Name }
    }
}

function Get-DiskFree($Drive) { (New-Object IO.DriveInfo($Drive)).AvailableFreeSpace }

function Test-FreeSpace([string]$To, [long]$Bytes) {
    $drive = [IO.Path]::GetPathRoot($To)
    $free = Get-DiskFree $drive
    $reserve = [double]$week.minFreeDiskGiB * 1GB
    # Fetch required files first. Each list grants space for weights from what remains.
    if ($free - $Bytes -lt $reserve) {
        if ($week.filesOnly -and $drive -eq $disk.drive) { $pending[$To] = $Bytes }
        throw "$(Split-Path $To -Leaf) not fetched: the disk has $free bytes free, $reserve stay"
    }
}

# Curl keeps its own deadline even if the week ends. Stop only this download when stop.txt arrives.
function Invoke-FileCurl($Words) {
    Assert-FileTime
    $seconds = [math]::Floor(($fileEnd - [DateTime]::UtcNow).TotalSeconds)
    if ($seconds -lt 1) { throw "the time was up" }   # zero would remove curl's limit
    $start = New-Object Diagnostics.ProcessStartInfo
    $start.FileName = (Get-Command curl.exe).Source
    $start.UseShellExecute = $false
    $start.CreateNoWindow = $true
    $start.Arguments = "--max-time $seconds " + (($Words | ForEach-Object { Quote-Word $_ }) -join " ")
    $curl = [Diagnostics.Process]::Start($start)
    try {
        while (-not $curl.WaitForExit(500)) { Assert-FileTime }
        $code = $curl.ExitCode
    } finally {
        if (-not $curl.HasExited) { $curl.Kill(); $curl.WaitForExit() }
        $curl.Dispose()
    }
    Assert-FileTime
    return $code
}

# One file from its address to $To, there only once its size and sha256 are the registered ones.
function Get-Download($File, [string]$To, [string]$Part = "$To.part", [string]$EngineDir) {
    Assert-FileTime
    $limit = @()
    $speed = 300000
    if ($week.maxDownloadMBps -gt 0) {
        $bytes = [math]::Max(1L, [long][math]::Floor([decimal]$week.maxDownloadMBps * 1000000))
        $limit = @("--limit-rate", $bytes)
        if ($bytes -lt 600000) { $speed = [math]::Floor($bytes / 2) }
    }
    Say "fetching $($File.url)"
    $words = @("-sSL", "--fail", "-C", "-", "--connect-timeout", 15) + $limit + @("--speed-limit", $speed, "--speed-time", 15, "-o", $Part, $File.url)
    $restarted = $false
    for ($i = 0; $i -lt 20; $i++) {
        $have = if (Test-Path -LiteralPath $Part -PathType Leaf) { (Get-Item -LiteralPath $Part).Length } else { 0 }
        if ($have -gt $File.bytes) {
            Remove-Item -LiteralPath $Part -Force
            $have = 0
        }
        if ($have -lt $File.bytes) {
            Test-FreeSpace $To ($File.bytes - $have)
            $code = Invoke-FileCurl $words
            if ($code -eq 33 -and $have) {
                # This server cannot resume. Check space for a fresh copy on the next pass.
                Remove-Item -LiteralPath $Part -Force
                continue
            }
        }
        if ((Test-Path -LiteralPath $Part -PathType Leaf) -and (Get-Item -LiteralPath $Part).Length -ge $File.bytes) {
            $sha = Get-FileSha $Part
            Assert-FileTime
            if ($sha -eq $File.sha256 -and (Get-Item -LiteralPath $Part).Length -eq $File.bytes) {
                if ($EngineDir) { Assert-EngineFree $EngineDir }
                Move-Item -LiteralPath $Part -Destination $To -Force
                return
            }
            Remove-Item -LiteralPath $Part -Force
            if (-not $have -or $restarted) { throw "$($File.url) gave $sha, registered is $($File.sha256)" }
            # A bad prefix can spoil a good download. Try once without it.
            $restarted = $true
            continue
        }
        Wait-FileSeconds 5
    }
    if (Test-Path -LiteralPath $Part) { throw "$($File.url) gave only part of the file" }
    throw "$($File.url) gave nothing, registered is $($File.sha256)"
}

# A program without a mark can still be running from this folder.
function Assert-EngineFree([string]$Dir) {
    if (-not (Test-Path -LiteralPath $Dir)) { return }
    $prefix = $Dir + [IO.Path]::DirectorySeparatorChar
    foreach ($p in Get-Process) {
        $path = $p.Path
        if ($path -and $path.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase)) {
            throw "a process is running from engines\$(Split-Path $Dir -Leaf)"
        }
    }
}

# Leave a working install alone. A missing or damaged unpack can be restored from the verified wheel.
function Install-Wheel($Engine, [string]$Dir, $Wrong) {
    $wheel = $Engine.wheel
    $path = Join-Path $Dir $wheel.name
    $null = New-Item -ItemType Directory -Force $Dir
    if ($wheel.name -in $Wrong) {
        Get-Download $wheel $path -EngineDir $Dir
        Say "$($wheel.name): fetched"
    }
    if ($Wrong.Count) {
        Assert-FileTime
        Add-Type -AssemblyName System.IO.Compression.FileSystem
        $zip = [IO.Compression.ZipFile]::OpenRead($path)
        try { Test-FreeSpace $path ($zip.Entries | Measure-Object -Property Length -Sum).Sum }
        finally { $zip.Dispose() }
        $stage = Join-Path $Dir "package.new"
        if (Test-Path -LiteralPath $stage) { Remove-Item -LiteralPath $stage -Recurse -Force }
        try {
            [IO.Compression.ZipFile]::ExtractToDirectory($path, $stage)
            foreach ($file in $Engine.files.PSObject.Properties) {
                if ($file.Name -eq $wheel.name) { continue }
                $dll = Join-Path $stage $file.Name.Substring("package\".Length)
                if ((Get-FileSha $dll) -ne $file.Value) { throw "Wrong library in $path" }
            }
            $package = Join-Path $Dir "package"
            Assert-FileTime
            Assert-EngineFree $Dir
            if (Test-Path -LiteralPath $package) { Remove-Item -LiteralPath $package -Recurse -Force }
            Move-Item -LiteralPath $stage -Destination $package
        } finally {
            if (Test-Path -LiteralPath $stage) { Remove-Item -LiteralPath $stage -Recurse -Force }
        }
    }
    Assert-FileTime
    $py = Join-Path $Dir "py"
    if (-not (Test-Path -LiteralPath (Join-Path $py "python.exe") -PathType Leaf)) {
        $python = Join-Path $Engine.pythonHome "python.exe"
        if (-not (Test-Path -LiteralPath $python -PathType Leaf)) { throw "Missing $python for $path" }
        $kind = if ($env:OS -eq "Windows_NT") { "Junction" } else { "SymbolicLink" }
        $null = New-Item -ItemType $kind -Path $py -Target $Engine.pythonHome
    }
    foreach ($script in $Engine.scripts) {
        Assert-FileTime
        Copy-Item -LiteralPath (Join-Path $WeekDir $script) -Destination $Dir -Force
    }
}

# The engine's dir as the registry names it: left as it is when it is that, else fetched whole beside it, then exchanged.
function Install-Engine($Engine) {
    $dir = Join-Path $week.engineDir $Engine.dir
    $wrong = @(Get-WrongFiles $dir $Engine.files)
    if ($Engine.wheel -or ($wrong.Count -and @($Engine.zips).Count)) { Assert-FileTime; Assert-EngineFree $dir }
    if ($Engine.wheel) { Install-Wheel $Engine $dir $wrong; return }
    if (-not $wrong.Count) { return }
    if (-not @($Engine.zips).Count) { throw "engines\$($Engine.dir) is not the registered build ($($wrong -join ', ')), and it is built, not fetched" }
    $new = "$dir.new"
    if (Test-Path -LiteralPath $new) { Remove-Item -LiteralPath $new -Recurse -Force }
    $null = New-Item -ItemType Directory -Force $new
    try {
        $ProgressPreference = "SilentlyContinue"
        foreach ($zip in @($Engine.zips)) {
            $to = Join-Path $new "download.zip"
            # A partial archive must outlive the staging folder, even when a build needs two archives.
            $part = "$dir.$($zip.sha256).part"
            Get-Download $zip $to $part
            Assert-FileTime
            Expand-Archive -LiteralPath $to -DestinationPath $new -Force
            Remove-Item -LiteralPath $to -Force
        }
        $wrong = @(Get-WrongFiles $new $Engine.files)
        if ($wrong.Count) { throw "the download for engines\$($Engine.dir) is not the registered build ($($wrong -join ', '))" }
        Assert-FileTime
        Assert-EngineFree $dir
        if (Test-Path -LiteralPath $dir) {
            if (Test-Path -LiteralPath "$dir.old") { Remove-Item -LiteralPath "$dir.old" -Recurse -Force }
            Move-Item -LiteralPath $dir -Destination "$dir.old"
        }
        Move-Item -LiteralPath $new -Destination $dir
        Say "engines\$($Engine.dir): fetched"
    } finally {
        if (Test-Path -LiteralPath $new) { Remove-Item -LiteralPath $new -Recurse -Force }
    }
}

# The file's sha256, read from its bytes on this host: what the records say they ran on.
function Install-Model($Model) {
    Assert-FileTime
    $path = Join-Path $week.modelDir $Model.name
    if ((Test-Path -LiteralPath $path) -and (Get-Item -LiteralPath $path).Length -eq [int64]$Model.bytes) {
        $sha = (Get-FileSha $path).ToLower()
        if ($sha -eq $Model.sha256) { return $sha }
        Say "$($Model.name) has the registered size and another sha256, $sha"
    }
    $null = [IO.Directory]::CreateDirectory($week.modelDir)
    # A previous list may have used another name for the same bytes.
    # A complete part can move into place even when there is no room for a copy.
    foreach ($other in Get-ChildItem -LiteralPath $week.modelDir -File | Sort-Object { $_.FullName -ne "$path.part" }) {
        Assert-FileTime
        if ($other.Length -ne [int64]$Model.bytes -or $other.FullName -eq $path) { continue }
        if ((Get-FileSha $other.FullName) -eq $Model.sha256) {
            if ($other.FullName -eq "$path.part") {
                Assert-FileTime
                Move-Item -LiteralPath $other.FullName -Destination $path -Force
                return $Model.sha256
            }
            Assert-FileTime $Model.bytes
            Test-FreeSpace $path $Model.bytes
            Copy-Item -LiteralPath $other.FullName -Destination $path -Force
            return $Model.sha256
        }
    }
    if (-not $Model.url) { throw "$($Model.name) as registered is not on this host, and no address is registered" }
    Get-Download $Model $path
    Say "$($Model.name): fetched"
    return $Model.sha256
}

# What the lists cannot have today, with the reason: run_job.ps1 leaves its runs out and says why.
function Get-NotReady {
    $rate = $week.maxDownloadMBps
    if ($week.PSObject.Properties["maxDownloadMBps"] -and
        (($rate -isnot [int] -and $rate -isnot [long] -and $rate -isnot [double] -and $rate -isnot [decimal]) -or
         $rate -lt 0 -or [double]::IsNaN($rate) -or [double]::IsInfinity($rate))) {
        throw "maxDownloadMBps must be a number greater than or equal to zero"
    }
    $pending = @{}
    $disk = @{ drive = [IO.Path]::GetPathRoot($WeekDir); rows = @() }
    $out = [ordered]@{ tools = [ordered]@{}; models = [ordered]@{} }
    foreach ($e in @($week.engines | Where-Object { $_ })) { try { Install-Engine $e } catch { $out.tools[[string]$e.tool] = "$_"; Say "not ready: $_" } }
    $shas = [ordered]@{}
    $since = [Diagnostics.Stopwatch]::StartNew()
    foreach ($m in @($week.models | Where-Object { $_ })) { try { $shas[[string]$m.name] = Install-Model $m } catch { $out.models[[string]$m.name] = "$_"; Say "not ready: $_" } }
    Write-Utf8 (Join-Path $WeekDir "model-sha256.json") ($shas | ConvertTo-Json)
    Say "$($shas.Count) model files read and as registered, in $([int]$since.Elapsed.TotalSeconds) s"
    if ($week.filesOnly) {
        # Read after fetching so a completed download is counted only in the free space.
        $disk.free = Get-DiskFree $disk.drive
        # A failed transfer can leave a usable prefix even when space did not stop it.
        foreach ($model in $week.models) {
            if (-not $out.models.Contains($model.name) -or [IO.Path]::GetPathRoot($week.modelDir) -ne $disk.drive) { continue }
            $path = Join-Path $week.modelDir $model.name
            if ($pending.ContainsKey($path)) { continue }
            $have = if (Test-Path -LiteralPath "$path.part") { (Get-Item -LiteralPath "$path.part").Length } else { 0 }
            $pending[$path] = if ($have -gt $model.bytes) { $model.bytes } else { $model.bytes - $have }
        }
        $disk.fetch = [long]($pending.Values | Measure-Object -Sum).Sum
        $disk.oldCaches = 0L
        $lacks = @()
        foreach ($part in $week.parts) {
            $dir = Join-Path (Join-Path $WeekDir 'jobs') $part.invocation
            $available = $disk.free - $disk.fetch
            $helper = Join-Path $dir 'package_cache.ps1'
            $details = Join-Path $dir 'job.json'
            if (!(Test-Path -LiteralPath $helper -PathType Leaf) -or !(Test-Path -LiteralPath $details -PathType Leaf)) {
                $lack = [long]$part.weightBytes + $week.minFreeDiskGiB * 1GB - $available
                $lacks += $lack
                if ($part.weightBytes -and $lack -gt 0) { $disk.rows += "$($part.tag) (job details unavailable)" }
                continue
            }
            . $helper
            $job = Get-Content -LiteralPath $details -Raw -Encoding UTF8 | ConvertFrom-Json
            if ([IO.Path]::GetPathRoot($week.modelDir) -eq $disk.drive) {
                # The list clears these before it asks for room.
                $old = [long](Get-EngineCaches $week.modelDir $job | Measure-Object -Property Length -Sum).Sum
                $disk.oldCaches = [math]::Max($disk.oldCaches, $old)
                $available += $old
            }
            $lack = [long]$part.weightBytes + $week.minFreeDiskGiB * 1GB - $available
            $lacks += $lack
            if (-not $part.weightBytes -or $lack -le 0) { continue }
            $plan = Initialize-PackageWeights $dir $job $week.minFreeDiskGiB -Preview -Free $available
            foreach ($id in $plan.refused.Keys | Sort-Object) {
                $disk.rows += "$($part.tag)/$id ($($plan.refused[$id]))"
            }
        }
        $disk.short = ($lacks | Measure-Object -Maximum).Maximum
        $out.disk = $disk
    }
    return $out
}

# ---------------------------------------------------------------- the lists

# Ends every process a list of this week left running: its run_job.ps1 and the shell of an engine both have this week's
# logs in their command line; what they started goes with them. Then no graphics preference is left on a tool, unless
# another uses the host by now: it may be that one's, and run_job.ps1 removes a leftover before it runs the tool.
function Stop-Lists([switch]$PrivateOnly) {
    if ($week.filesOnly) { return }     # no list ran, and one that another program runs is not ours to clear
    $ErrorActionPreference = "Continue"
    $logs = Join-Path $WeekDir "logs"
    foreach ($p in @(Get-CimInstance Win32_Process | Where-Object { "$($_.CommandLine)".Contains($logs) -and $_.ProcessId -ne $PID })) {
        Say "ending the list's process $($p.ProcessId)"
        & "$env:SystemRoot\System32\taskkill.exe" /PID $p.ProcessId /T /F 2>&1 | Out-Null
    }
    # A forced stop can bypass the list's finally block. Its private weights also have to stay out of the transfer.
    foreach ($part in $week.parts) {
        if (-not $part.weightBytes) { continue }
        $jobDir = Join-Path (Join-Path $WeekDir 'jobs') $part.invocation
        try {
            . (Join-Path $jobDir 'package_cache.ps1')
            Clear-PackageWeights $jobDir (Get-Content -LiteralPath (Join-Path $jobDir 'job.json') -Raw -Encoding UTF8 | ConvertFrom-Json)
        } catch { Say "CPU weight cache cleanup failed: $_" }
    }
    if ($PrivateOnly -or @(Get-OtherMarks).Count) { return }
    foreach ($dir in @(Get-ChildItem -LiteralPath $week.engineDir -Directory | Where-Object { $_.Name -like "litert*" })) {
        $exe = Join-Path $dir.FullName "litert_lm_advanced_main_windows.exe"
        if ($null -ne (Get-GpuPreference $exe)) { Say "graphics preference on $($dir.Name): $(if (Remove-GpuPreference $exe) { 'removed' } else { 'STILL SET' })" }
    }
    # another release's names of the model files (run_job.ps1): links, not the files
    foreach ($dir in @(Get-ChildItem -LiteralPath $week.modelDir -Directory | Where-Object { $_.Name -like "@*" })) { Remove-Item -LiteralPath $dir.FullName -Recurse -Force }
}

function Quote-Word([string]$Word) {
    if ($Word -match "\s") { return "`"$Word`"" }
    return $Word
}

function Start-Script([string]$File, [string[]]$Words) {
    $line = (@("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", $File) + $Words | ForEach-Object { Quote-Word $_ }) -join " "
    $p = Start-Process -FilePath $PowerShell -ArgumentList $line -WindowStyle Hidden -PassThru
    $null = $p.Handle   # keeps ExitCode readable after the exit
    return $p
}

# One list through run_job.ps1 -> its job.done's text
function Invoke-List($Part) {
    $logDir = Join-Path (Join-Path $WeekDir "logs") $Part.invocation
    $child = Start-Script $Runner (@("-JobDir", (Join-Path (Join-Path $WeekDir "jobs") $Part.invocation), "-LogDir", $logDir,
            "-ModelDir", $week.modelDir, "-EngineDir", $week.engineDir, "-DeviceModel", $week.deviceModel,
            "-LitertDirName", $week.litertDir, "-StopAt", (Get-Utc $week.stopAt).ToString("yyyy-MM-dd'T'HH:mm:ss'Z'")) + @($Part.options))
    $since = [Diagnostics.Stopwatch]::StartNew()
    while (-not $child.WaitForExit(2000)) {
        if ($week.releaseAt -and [DateTime]::UtcNow -ge (Get-Utc $week.releaseAt)) {
            Stop-Lists
            return "STOPPED the PC is due back"
        }
        if (Test-Path -LiteralPath $StopPath) { Stop-Lists; return "STOPPED stop.txt was there" }
        if ($since.Elapsed.TotalMinutes -ge [double]$week.renewMinutes) {
            Update-Marks
            Say "$($Part.tag): $(@(Get-ChildItem -LiteralPath $logDir -Filter "*_run*.json" -ErrorAction SilentlyContinue).Count) launches done"
            $since.Restart()
        }
    }
    $done = Read-Text (Join-Path $logDir "job.done")
    if (-not $done -and $Part.weightBytes) { Stop-Lists }
    return $(if ($done) { $done } else { "FAILED run_job.ps1 ended without its job.done, exit $($child.ExitCode)" })
}

function Invoke-Week {
    $fileEnd = Get-Utc $week.stopAt
    # nobody else's: a running week would hold the mutex
    foreach ($path in Get-MarkPaths) {
        if ((Test-Path -LiteralPath $path) -and (Test-Own $path)) { Say "a mark an earlier week left: $(Read-Text $path)"; Remove-Item -LiteralPath $path -Force }
    }
    if (Test-Path -LiteralPath $StopPath) { return "STOPPED stop.txt was there" }
    if ([DateTime]::UtcNow -ge $fileEnd) { return "NOTFREE the time was up" }
    $null = Start-Script $PSCommandPath @("-WeekDir", $WeekDir, "-Do", "guard", "-DriverPid", "$PID")
    $why = Wait-Free
    if ($why) { return "NOTFREE $why" }
    Say $(if ($week.filesOnly) { "nobody else's mark is there: started" } else { "the host is free and quiet: started" })
    $notReady = Get-NotReady | ConvertTo-Json -Depth 4
    if ($week.filesOnly) {
        Write-Utf8 (Join-Path $WeekDir "not-ready.json") $notReady
        return "OK"
    }
    $bad = @()
    foreach ($part in @($week.parts)) {
        if ([DateTime]::UtcNow -ge (Get-Utc $week.stopAt)) { Say "$($part.tag): not started, the time was up"; continue }
        Write-Utf8 (Join-Path (Join-Path (Join-Path $WeekDir "jobs") $part.invocation) "not-ready.json") $notReady
        if (Test-Path -LiteralPath $StopPath) { return "STOPPED stop.txt was there" }
        Say "$($part.tag): started ($($part.invocation))"
        $done = Invoke-List $part
        Say "$($part.tag): $done"
        if ($done -like "STOPPED*") { return $done }
        if ($done -ne "OK") { $bad += "$($part.tag): $done" }
    }
    return $(if ($bad.Count) { "FAILED $($bad -join '; ')" } else { "OK" })
}

# After a week whose process is gone.
function Close-Dead([string]$Why) {
    Say "the week ended without its end: $Why"
    Stop-Lists
    Clear-Marks
    Write-Utf8 $DonePath "FAILED $Why"
}

switch ($Do) {
    "start" {
        # A full disk can leave an empty file. The sender waits for a nonempty answer.
        $done = Read-Text $DonePath
        if ($done) { "CLOSED $done"; break }
        if ((Test-Path -LiteralPath $LogPath) -or (Test-Path -LiteralPath $DonePath) -or
            (Test-Path -LiteralPath (Join-Path $WeekDir "model-sha256.json"))) {
            if (-not (Enter-Only)) { "RUNNING"; break }
            Close-Dead "the host restarted, or the week's processes were ended"
            "CLOSED $(Read-Text $DonePath)"
            break
        }
        $line = "$(Quote-Word $PowerShell) -NoProfile -ExecutionPolicy Bypass -File $(Quote-Word $PSCommandPath) -WeekDir $(Quote-Word $WeekDir) -Do run"
        $r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{ CommandLine = $line; CurrentDirectory = $WeekDir }
        if ($r.ReturnValue -ne 0) { throw "Windows did not start the week: Win32_Process Create returned $($r.ReturnValue)" }
        "STARTED"
    }
    "run" {
        $result = $Another
        if (Enter-Only) {
            $result = "FAILED it did not start"
            try {
                Say "week $(Split-Path $WeekDir -Leaf), pid $PID"
                $result = Invoke-Week
            } catch {
                $result = "FAILED $_"
                Say "failed: $_"
                try { Stop-Lists } catch { Say "failed: $_" }
            } finally {
                try { Clear-Marks } catch { $result = "FAILED the marks: $_" }
                Write-Utf8 $DonePath $result
            }
        } elseif (-not (Test-Path -LiteralPath $LogPath)) { Say $Another; Write-Utf8 $DonePath $Another }   # else this week runs already
    }
    "guard" {
        try { (Get-Process -Id $DriverPid -ErrorAction Stop).WaitForExit() } catch { }
        if (Read-Text $DonePath) { break }
        # The next driver can already hold marks with the same label.
        if (-not (Enter-Only)) { Stop-Lists -PrivateOnly; break }
        if (-not (Read-Text $DonePath)) { Close-Dead "its process was ended" }
    }
    "look" {
        $lines = @(Get-NotFree -Notes)
        $lines | Select-Object -First ($lines.Count - 1)
        $(if ($lines[-1]) { "NOTFREE $($lines[-1])" } else { "FREE" })
    }
}
