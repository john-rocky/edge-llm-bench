# The job owns only its marked folders and the XNNPACK files of the model named in job.json.
function Get-WeightPath([string]$JobDir, $Entry) {
    if ($Entry.folder -cnotmatch '\Aweights-[0-9a-f]{20}\z') { throw "Invalid CPU weight cache folder" }
    $path = Join-Path $JobDir $Entry.folder
    foreach ($dir in $JobDir, $path) {
        if ((Test-Path -LiteralPath $dir) -and ((Get-Item -LiteralPath $dir -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw "Refusing a link at $dir"
        }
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
            Remove-Item -LiteralPath $mark -Force
            [IO.Directory]::Delete($path)
        }
    }
}

function Initialize-PackageWeights([string]$JobDir, $Job, [double]$SpareGiB, [switch]$Resume) {
    $need = ($Job.cpuWeights | Measure-Object -Property bytes -Sum).Sum
    $free = (New-Object IO.DriveInfo([IO.Path]::GetPathRoot($JobDir))).AvailableFreeSpace
    if ($free -lt $need + $SpareGiB * 1GB) { throw "CPU weight cache needs $need bytes with $SpareGiB GiB left free" }
    foreach ($entry in $Job.cpuWeights) {
        $path = Get-WeightPath $JobDir $entry
        if (Test-Path -LiteralPath $path) {
            if ($Resume) { continue }
            throw "CPU weight cache folder already in use at $path"
        }
        $null = [IO.Directory]::CreateDirectory($path)
        [IO.File]::WriteAllText((Join-Path $path '.bench-weights'), $entry.model)
    }
}
