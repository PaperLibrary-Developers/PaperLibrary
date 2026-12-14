param(
    [string]$OutputDir = "dist/windows-check",
    [string]$TempRoot,
    [switch]$PackageOnly,
    [ValidateSet("Full", "Source", "Bundle", "Build", "Archive")]
    [string]$Scope = "Full",
    [string]$ArchivePath
)

$ErrorActionPreference = "Stop"
if ($PackageOnly -and $Scope -ne "Full") { throw "-PackageOnly cannot be combined with -Scope $Scope" }
if (($Scope -eq "Archive") -ne [bool]$ArchivePath) { throw "Use -Scope Archive with -ArchivePath" }
if ($ArchivePath) { $ArchivePath = (Resolve-Path -LiteralPath $ArchivePath).Path }
$checkSource = -not $PackageOnly -and $Scope -in @("Full", "Source")
$repo = Split-Path -Parent $PSScriptRoot
if ($TempRoot) { $TempRoot = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($TempRoot) }
$envNames = @("TEMP", "TMP", "TMPDIR", "PYTHONUTF8", "SCILIB_PATH")
$originalEnv = @{}
foreach ($name in $envNames) { $originalEnv[$name] = [Environment]::GetEnvironmentVariable($name) }
$verificationStages = [System.Collections.Generic.List[object]]::new()

function Invoke-Checked {
    param([string]$Program, [string[]]$Arguments, [string]$Log)
    if ($Log -and $env:GITHUB_STEP_SUMMARY) {
        & $Program @Arguments 2>&1 | ForEach-Object { $_.ToString() } | Tee-Object -FilePath $Log
    } else {
        & $Program @Arguments
    }
    if ($LASTEXITCODE -ne 0) { throw "$Program exited with code $LASTEXITCODE" }
}

function Invoke-VerificationStage {
    param([string]$Name, [scriptblock]$Check)
    $timer = [Diagnostics.Stopwatch]::StartNew()
    $status = "Failed"
    if ($env:GITHUB_ACTIONS -eq "true") { Write-Output "::group::$Name" }
    else { Write-Output "[$Name]" }
    try {
        & $Check
        $status = "Passed"
    } finally {
        $verificationStages.Add([ordered]@{
            name = $Name
            status = $status
            seconds = [math]::Round($timer.Elapsed.TotalSeconds, 1)
        })
        if ($env:GITHUB_ACTIONS -eq "true") { Write-Output "::endgroup::" }
    }
}

function New-BuildScratch {
    $candidates = if ($TempRoot) {
        @($TempRoot)
    } else {
        @($env:RUNNER_TEMP, (Join-Path ([Environment]::GetFolderPath("LocalApplicationData")) "PaperLibraryBuild"),
          [IO.Path]::GetTempPath())
    }
    $repoPath = [IO.Path]::GetFullPath($repo).TrimEnd('\')
    $failures = @()
    foreach ($base in $candidates) {
        if (-not $base) { continue }
        $path = [IO.Path]::GetFullPath((Join-Path $base ("pl-check-" + [Guid]::NewGuid().ToString("N"))))
        if ($path.StartsWith("$repoPath\", [StringComparison]::OrdinalIgnoreCase)) {
            $failures += "$base is inside the repository"
            continue
        }
        try {
            $null = [IO.Directory]::CreateDirectory($path)
            $file = Join-Path $path "write-probe"
            [IO.File]::WriteAllText($file, "ok")
            [IO.File]::Delete($file)
            return $path
        } catch {
            $failures += "$base ($($_.Exception.Message))"
            try { [IO.Directory]::Delete($path) } catch {}
        }
    }
    throw ("Cannot create a writable build temp directory outside the repository. " +
           "Pass -TempRoot with a writable external folder. Tried: " + ($failures -join ", "))
}

function Test-ReleaseArchive {
    param([string]$Zip)
    $extracted = Join-Path $scratch "extracted"
    Invoke-VerificationStage "API contracts in extracted release ZIP" {
        Invoke-Checked "python" @("-B", "-m", "zipfile", "-e", $zip, $extracted)
        $packagePython = Join-Path $extracted "runtime/portable/python.exe"
        $packageContracts = Join-Path $extracted "tools/contract_check.py"
        Invoke-Checked $packagePython @("-X", "utf8", "-B", "-c", $assertTemp, $extracted, $scratch)
        Invoke-Checked $packagePython @("-X", "utf8", "-B", $packageContracts,
                                      "--json", (Join-Path $run "package-contracts.json"))
    }
    # The native launcher uses a fixed port and a single-instance mutex. Never steal a local desktop session.
    if (-not $PackageOnly -and $env:GITHUB_ACTIONS -eq "true") {
        Invoke-VerificationStage "Native WebView2 launch from extracted ZIP" {
            Invoke-Checked "node" @("test/ui-smoke/packaged-launcher.mjs", $extracted)
        }
    }
}

$scratch = $null
$run = $null
Push-Location $repo
try {
    $scratch = New-BuildScratch
    foreach ($name in @("TEMP", "TMP", "TMPDIR")) { [Environment]::SetEnvironmentVariable($name, $scratch) }
    $env:PYTHONUTF8 = "1"
    Write-Output "Build temp: $scratch"
    $assertTemp = @'
import pathlib, sys, tempfile
root, expected = (pathlib.Path(value).resolve() for value in sys.argv[1:])
actual = pathlib.Path(tempfile.gettempdir()).resolve()
if actual != expected or actual.is_relative_to(root):
    raise SystemExit(f'Expected a writable temporary folder outside {root}, got {actual}. Set -TempRoot.')
'@
    Invoke-Checked "python" @("-B", "-c", $assertTemp, $repo, $scratch)
    $nativeProbe = @'
$ErrorActionPreference = 'Stop'
$temp = [IO.Path]::GetTempPath().TrimEnd([IO.Path]::DirectorySeparatorChar)
if ($temp -ne $env:TMP) { throw 'Windows PowerShell did not use the build temp. Set -TempRoot.' }
$file = Join-Path $temp 'native-write-probe'
[IO.File]::WriteAllText($file, 'ok')
[IO.File]::Delete($file)
'@
    Invoke-Checked "powershell.exe" @("-NoProfile", "-Command", $nativeProbe)

    $output = (New-Item -ItemType Directory -Force -Path $OutputDir).FullName
    $run = (New-Item -ItemType Directory -Path (Join-Path $output ([guid]::NewGuid().ToString("N")))).FullName
    if ($Scope -eq "Archive") {
        Test-ReleaseArchive $ArchivePath
        return
    }

    if (-not $checkSource) {
        $buildRuntime = (New-Item -ItemType Directory -Path (Join-Path $scratch "runtime")).FullName
        $existingPortable = Join-Path $repo "runtime/portable"
        if ($PackageOnly -and (Test-Path -LiteralPath $existingPortable -PathType Container)) {
            Copy-Item -LiteralPath $existingPortable -Destination $buildRuntime -Recurse
        }
    } else {
        $testSource = (New-Item -ItemType Directory -Path (Join-Path $scratch "source")).FullName
        $testFiles = @("paperlib", "public", "shared", "test", "tools", "launcher", "vendor", "assets", "installer",
                       "requirements.txt", "version.json", "使用说明.txt", "README.md")
        Copy-Item -LiteralPath $testFiles -Destination $testSource -Recurse
        $buildRuntime = Join-Path $testSource "runtime"
    }
    Invoke-VerificationStage "Build and verify portable Python" {
        Invoke-Checked "python" @("tools/make_portable.py", "--runtime-dir", $buildRuntime)
    }
    $stagedPortable = Join-Path $buildRuntime "portable"

    if ($checkSource) {
        if (-not $env:SCILIB_PATH) {
            $reference = Join-Path (Split-Path -Parent $repo) "Sci-lib"
            if (Test-Path -LiteralPath $reference -PathType Container) { $env:SCILIB_PATH = $reference }
        }
        Push-Location $testSource
        try {
            $testPython = Join-Path $stagedPortable "python.exe"
            Invoke-VerificationStage "Staged source checks" {
                Invoke-Checked $testPython @("-X", "utf8", "-B", "-c", $assertTemp, $testSource, $scratch)
                Invoke-Checked $testPython @("-X", "utf8", "-B", "tools/lint_check.py")
                Invoke-Checked "node" @("test/ui-smoke/check-imports.mjs")
            }
            Invoke-VerificationStage "Python regression tests" {
                $testArgs = if ($Scope -eq "Source") {
                    @((Join-Path $repo ".github/scripts/timed_unittest.py"), $run)
                } else {
                    @("-m", "unittest", "discover", "-s", "test", "-b")
                }
                Invoke-Checked $testPython (@("-X", "utf8", "-B") + $testArgs) `
                    (Join-Path $run "python-tests.log")
            }
            Invoke-VerificationStage "Node regression tests" {
                $nodeTests = @(Get-ChildItem -Path "test/js" -Filter "*.test.mjs" | ForEach-Object FullName)
                Invoke-Checked "node" (@("--test", "--test-reporter=tap") + $nodeTests) (Join-Path $run "node-tests.log")
            }
            Invoke-VerificationStage "API contracts in staged source" {
                Invoke-Checked $testPython @("-X", "utf8", "-B", "tools/contract_check.py",
                                             "--json", (Join-Path $run "contracts.json"))
            }
        }
        finally { Pop-Location }
        if ($Scope -eq "Source") { return }
    }

    $packageRoot = Join-Path $scratch "bundle"
    $zip = Join-Path $scratch "PaperLibrary-smoke.zip"
    Invoke-VerificationStage "Build release ZIP" {
        Invoke-Checked "python" @("-X", "utf8", "-B", "tools/release.py", "--out", $packageRoot,
                                  "--portable-dir", $stagedPortable)
        $package = Get-ChildItem -LiteralPath $packageRoot -Directory -Filter "PaperLibrary-*" | Select-Object -First 1
        if (-not $package) { throw "Release build produced no package" }
        Invoke-Checked "python" @("-X", "utf8", "-B", "tools/package_zip.py", "--src", $package.FullName, "--out", $zip)
    }
    if ($Scope -ne "Build") { Test-ReleaseArchive $zip }
    Copy-Item -LiteralPath $zip -Destination $run
    Write-Output "Verification artifacts: $run"
}
finally {
    foreach ($name in $envNames) { [Environment]::SetEnvironmentVariable($name, $originalEnv[$name]) }
    Pop-Location
    if ($env:GITHUB_STEP_SUMMARY -and $run) {
        try {
            ConvertTo-Json -InputObject $verificationStages.ToArray() |
                Set-Content -LiteralPath (Join-Path $run "verification-stages.json") -Encoding utf8
        } catch { Write-Warning "Could not save Windows verification details: $_" }
    }
    if ($scratch -and (Test-Path -LiteralPath $scratch)) {
        $item = Get-Item -LiteralPath $scratch -Force
        if ($item.FullName -ceq $scratch -and $item.Name -match '^pl-check-[0-9a-f]{32}$' -and
            -not ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            try { Remove-Item -LiteralPath $item.FullName -Recurse -Force -ErrorAction Stop }
            catch { Write-Warning "Could not remove build temp: $scratch ($($_.Exception.Message))" }
        }
    }
}
