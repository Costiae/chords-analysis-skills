<#
.SYNOPSIS
  One-shot reproducible deployment for the chords-analysis skill (Windows).

.DESCRIPTION
  Creates a self-contained Python 3.9 environment next to this script and installs
  every dependency, without conda and without touching the system Python.

  Layout created under -Root (default: the repo root that contains this script):
    .venv39\              Python 3.9 + all packages
    .cache\pip            pip wheel cache (kept off C:)
    .cache\uv             uv download cache
    .cache\python         uv-managed Python 3.9 (keep while using .venv39)
    .cache\torch          demucs / harmonix checkpoints
    .cache\huggingface    HF downloads
    .cache\models         BTC + manifest-declared weights

  Model caches can be regenerated independently of the Python runtime.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File deploy.ps1
  powershell -ExecutionPolicy Bypass -File deploy.ps1 -Mirror none   # official HF
#>
param(
  [string]$Root = $PSScriptRoot,
  [string]$Mirror = $(if ($env:CHORDS_HF_MIRROR) { $env:CHORDS_HF_MIRROR } else { "https://hf-mirror.com" }),
  [string]$IndexUrl = "",
  [switch]$SkipWeights
)

$ErrorActionPreference = "Stop"
$Root = (Resolve-Path -LiteralPath $Root).Path
$SkillDir = Join-Path $Root "skills\chords-analysis"
$Requirements = Join-Path $SkillDir "requirements.txt"
if (-not (Test-Path -LiteralPath $Requirements -PathType Leaf)) {
  throw "Requirements file not found: $Requirements"
}
$Venv = Join-Path $Root ".venv39"
$Py = Join-Path $Venv "Scripts\python.exe"
$Cache = Join-Path $Root ".cache"

Write-Host "== chords-analysis deploy ==" -ForegroundColor Cyan
Write-Host "root   : $Root"
Write-Host "python : $Py"
Write-Host "cache  : $Cache"

function Invoke-External {
  param(
    [Parameter(Mandatory = $true)][string]$FilePath,
    [Parameter(Mandatory = $true)][string]$Label,
    [Parameter(Mandatory = $true)][object[]]$Arguments
  )

  # Report native exit codes consistently in Windows PowerShell and PowerShell 7.
  $PSNativeCommandUseErrorActionPreference = $false
  & $FilePath @Arguments
  $exitCode = $LASTEXITCODE
  if ($exitCode -ne 0) { throw "$Label failed (exit $exitCode)" }
}

# --- 0. preflight and cache redirection ---
$missingAudioTools = @("ffmpeg", "ffprobe") | Where-Object {
  -not (Get-Command $_ -CommandType Application -ErrorAction SilentlyContinue)
}
if ($missingAudioTools) {
  Write-Warning "Missing on PATH: $($missingAudioTools -join ', '). Install FFmpeg for audio workflows that need these tools."
}

[System.IO.Directory]::CreateDirectory($Cache) | Out-Null
$env:PIP_CACHE_DIR = Join-Path $Cache "pip"
if (-not $env:UV_CACHE_DIR) { $env:UV_CACHE_DIR = Join-Path $Cache "uv" }
if (-not $env:UV_PYTHON_INSTALL_DIR) { $env:UV_PYTHON_INSTALL_DIR = Join-Path $Cache "python" }
if (-not $env:MPLCONFIGDIR) { $env:MPLCONFIGDIR = Join-Path $Cache "matplotlib" }
$env:TORCH_HOME = Join-Path $Cache "torch"
$env:HF_HOME = Join-Path $Cache "huggingface"
$env:CHORDS_MODEL_DIR = Join-Path $Cache "models"
$env:CHORDS_HF_MIRROR = $Mirror
if ($Mirror -eq "none") { $env:HF_ENDPOINT = "https://huggingface.co" }
else { $env:HF_ENDPOINT = $Mirror }

# --- 1. uv ---
$uvCommand = Get-Command uv -CommandType Application -ErrorAction SilentlyContinue
if (-not $uvCommand) {
  Write-Host "[1/6] installing uv ..."
  $base = Get-Command py, python -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
  if (-not $base) { throw "No Python launcher found to bootstrap uv. Install Python 3.8+ or uv manually." }
  if ($base.Name -eq "py.exe") {
    Invoke-External -FilePath $base.Source -Label "pip install uv" -Arguments @("-3", "-m", "pip", "install", "--quiet", "--user", "uv")
    $scripts = & $base.Source -3 -c "import sysconfig; print(sysconfig.get_path('scripts', scheme='nt_user'))"
  } else {
    Invoke-External -FilePath $base.Source -Label "pip install uv" -Arguments @("-m", "pip", "install", "--quiet", "--user", "uv")
    $scripts = & $base.Source -c "import sysconfig; print(sysconfig.get_path('scripts', scheme='nt_user'))"
  }
  if ($LASTEXITCODE -ne 0 -or -not $scripts) { throw "Could not locate Python's user Scripts directory after installing uv." }
  $uvExe = Join-Path ($scripts | Select-Object -Last 1).Trim() "uv.exe"
  if (-not (Test-Path -LiteralPath $uvExe -PathType Leaf)) { throw "uv install failed; expected executable at $uvExe. Try: pip install --user uv" }
  $UvPath = $uvExe
} else {
  $UvPath = $uvCommand.Source
  Write-Host "[1/6] uv present: $UvPath"
}

# --- 2. Python 3.9 ---
Write-Host "[2/6] ensuring Python 3.9 ..."
$HasVenv = Test-Path -LiteralPath $Py -PathType Leaf
if (-not $HasVenv) {
  Invoke-External -FilePath $UvPath -Label "uv python install 3.9" -Arguments @("python", "install", "--no-bin", "--no-registry", "3.9")
}

# --- 3. venv ---
if (-not $HasVenv) {
  Write-Host "[3/6] creating venv at $Venv ..."
  Invoke-External -FilePath $UvPath -Label "uv venv" -Arguments @("venv", "--managed-python", "--python", "3.9", "--seed", $Venv)
} else {
  Write-Host "[3/6] venv exists"
}
Invoke-External -FilePath $Py -Label "Expected a working Python 3.9 in $Venv. Move that environment aside and retry. Interpreter check" -Arguments @("-c", "import sys; sys.exit(sys.version_info[:2] != (3, 9))")

# --- 4. packages (uv pip: parallel downloads, much faster than plain pip) ---
Write-Host "[4/6] installing packages ..."
$uvIndex = @()
if ($IndexUrl -ne "") { $uvIndex = @("--index-url", $IndexUrl) }
# madmom 0.16.1 needs numpy<1.24, setuptools<81 and a no-isolation build
Invoke-External -FilePath $UvPath -Label "install build dependencies" -Arguments (@("pip", "install", "--python", $Py) + $uvIndex + @("setuptools<81", "wheel", "cython", "numpy<1.24"))
try {
  Invoke-External -FilePath $UvPath -Label "install madmom" -Arguments (@("pip", "install", "--python", $Py) + $uvIndex + @("--no-build-isolation", "madmom==0.16.1"))
} catch {
  throw "$($_.Exception.Message). If the build could not find a compiler, install the Microsoft C++ Build Tools with the Desktop development with C++ workload and retry."
}
Invoke-External -FilePath $UvPath -Label "install requirements" -Arguments (@("pip", "install", "--python", $Py) + $uvIndex + @("-r", $Requirements))

# --- 5. dependency smoke test ---
Write-Host "[5/6] dependency smoke test ..."
$SmokeTest = @'
import madmom, librosa, soundfile, torch, transformers, mir_eval, music21
import allin1_infer, demucs_infer
from basic_pitch.inference import Model

print('analysis dependencies OK')
'@
Invoke-External -FilePath $Py -Label "dependency smoke test" -Arguments @("-W", "ignore", "-c", $SmokeTest)

# --- 6. weights ---
if (-not $SkipWeights) {
  Write-Host "[6/6] fetching model weights (endpoint: $env:HF_ENDPOINT) ..."
  Invoke-External -FilePath $Py -Label "fetch model weights" -Arguments @("-u", "-W", "ignore", (Join-Path $SkillDir "scripts\models.py"), "--fetch-all")
} else {
  Write-Host "[6/6] model weights skipped (-SkipWeights)"
}

Write-Host ""
Write-Host "Done. Use this interpreter:" -ForegroundColor Green
Write-Host "  $Py"
Write-Host ""
Write-Host "One-shot analysis:"
$RunScript = Join-Path $SkillDir "scripts\run_all.py"
Write-Host "  `$env:CHORDS_HF_MIRROR='$($Mirror.Replace("'", "''"))'"
Write-Host "  & '$($Py.Replace("'", "''"))' -W ignore '$($RunScript.Replace("'", "''"))' 'audio\song.wav' --outdir out"
Write-Host ""
Write-Host "run_all.py reuses the repo cache. For standalone scripts, set:"
foreach ($name in @("TORCH_HOME", "HF_HOME", "CHORDS_MODEL_DIR", "MPLCONFIGDIR")) {
  $value = [Environment]::GetEnvironmentVariable($name).Replace("'", "''")
  Write-Host "  `$env:$name='$value'"
}
