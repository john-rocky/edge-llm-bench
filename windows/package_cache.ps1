# The job owns only its marked folders and the XNNPACK files of the model named in job.json.
function Get-WeightPath([string]$JobDir, $Entry, [switch]$Preview) {
    if ($Entry.folder -cnotmatch '\Aweights-[0-9a-f]{20}\z') { throw "Invalid CPU weight cache folder" }
    $path = Join-Path $JobDir $Entry.folder
    foreach ($dir in $JobDir, $path) {
        if ((Test-Path -LiteralPath $dir) -and ((Get-Item -LiteralPath $dir -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw "Refusing a link at $dir"
        }
    }
    # Between creating or deleting the empty folder and moving its marker, the marker stands beside it.
    $pending = "$path.bench-weights"
    if (-not $Preview -and (Test-Path -LiteralPath $pending -PathType Leaf)) {
        if (((Get-Item -LiteralPath $pending -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) -or
                [IO.File]::ReadAllText($pending) -cne $entry.model) { throw "Wrong CPU weight cache marker at $pending" }
        if (Test-Path -LiteralPath $path) { [IO.Directory]::Delete($path) }   # only an empty folder
        [IO.File]::Delete($pending)
    }
    if (Test-Path -LiteralPath $path) {
        $mark = Join-Path $path '.bench-weights'
        if (-not (Test-Path -LiteralPath $mark -PathType Leaf)) { throw "Unmarked CPU weight cache at $path" }
        if (((Get-Item -LiteralPath $mark -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) -or
                [IO.File]::ReadAllText($mark) -cne $entry.model) { throw "Wrong CPU weight cache marker at $path" }
    }
    return $path
}

function Clear-PackageWeights([string]$JobDir, $Job) {
    foreach ($entry in $Job.cpuWeights) {
        $path = Get-WeightPath $JobDir $entry
        if (-not (Test-Path -LiteralPath $path -PathType Container)) { continue }
        $mark = Join-Path $path '.bench-weights'
        $rx = '^' + [regex]::Escape($entry.model) + '_\d+_\d+\.xnnpack_cache$'
        foreach ($file in Get-ChildItem -LiteralPath $path -File -Force) {
            if ($file.Name -match $rx -and -not ($file.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
                Remove-Item -LiteralPath $file.FullName -Force
            }
        }
        if (@(Get-ChildItem -LiteralPath $path -Force).Count -eq 1) {
            [IO.File]::Move($mark, "$path.bench-weights")
            [IO.Directory]::Delete($path)
            [IO.File]::Delete("$path.bench-weights")
        }
    }
}

# What earlier jobs of the local LiteRT-LM build left beside this job's models. The job clears it before it asks for room.
function Get-EngineCaches([string]$ModelDir, $Job) {
    $models = @($Job.launches | Where-Object { $_.tool -eq 'litert' } | ForEach-Object {
        if (($_.args -join ' ') -match '\{model:([^}]+)\}') { [regex]::Escape($Matches[1]) }
    })
    if (-not $models.Count) { return }
    $rx = '^(' + ($models -join '|') + ')_\d+(_\d+)?(\.xnnpack_cache|_mldrift_(weight|program)_cache\.bin)$'
    Get-ChildItem -LiteralPath $ModelDir -File | Where-Object { $_.Name -match $rx }
}

# The evening uses the same order and budget without creating folders.
function Initialize-PackageWeights([string]$JobDir, $Job, [double]$SpareGiB, [switch]$Resume,
        [switch]$Preview, [switch]$CheckReady, [long]$Free = (New-Object IO.DriveInfo([IO.Path]::GetPathRoot($JobDir))).AvailableFreeSpace) {
    $spare = [long]($SpareGiB * 1GB)
    $left = $Free - $spare
    $entries = @{}
    $groups = [ordered]@{}
    $out = @{ available = [math]::Max(0L, $left); wanted = 0L; refused = @{} }
    foreach ($entry in $Job.cpuWeights) {
        $path = Get-WeightPath $JobDir $entry -Preview:$Preview
        if ((Test-Path -LiteralPath $path) -and -not $Resume) { throw "CPU weight cache folder already in use at $path" }
        $entries["{job}\$($entry.folder)"] = $entry
    }
    foreach ($launch in $Job.launches) {
        $i = [array]::IndexOf($launch.args, '--cache-dir')
        if ($i -lt 0) { continue }
        if ($CheckReady -and (Get-NotReady $launch)) { continue }
        $key = $launch.args[$i + 1]
        if (-not $entries[$key]) { throw "Unknown CPU weight cache $key" }
        if (-not $groups.Contains($key)) { $groups[$key] = @() }
        $groups[$key] += $launch.id
    }
    foreach ($key in $groups.Keys) {
        $entry = $entries[$key]
        $path = Join-Path $JobDir $entry.folder
        if ($Resume -and (Test-Path -LiteralPath $path)) { continue }
        $out.wanted += $entry.bytes
        $why = ""
        if ($Resume -and ($groups[$key] | Where-Object { Get-ChildItem -LiteralPath $LogDir -Filter "${_}_run*.json" -File })) {
            $why = "$($entry.model): CPU weight cache missing after an earlier run"
        } elseif ($left -lt $entry.bytes) {
            $why = "$($entry.model): CPU weight cache needs $($entry.bytes) bytes, $Free bytes free, $spare stay, $left available"
        }
        if ($why) {
            if ($Preview) { $why = $entry.model } else { Say $why }
            foreach ($id in $groups[$key]) { $out.refused[$id] = $why }
            continue
        }
        $left -= $entry.bytes
        if ($Preview) { continue }
        $null = New-Item -ItemType File -Path "$path.bench-weights" -Value $entry.model -ErrorAction Stop
        $null = [IO.Directory]::CreateDirectory($path)
        [IO.File]::Move("$path.bench-weights", (Join-Path $path '.bench-weights'))
    }
    return $out
}
