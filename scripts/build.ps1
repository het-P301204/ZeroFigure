<#
.SYNOPSIS
  Reproducible ZeroFigure build: assets, licences, tests, PyInstaller (one-folder + single-file),
  portable ZIP, Inno Setup installer and self-tests of the packaged executables.
.EXAMPLE
  .\scripts\build.ps1                 # full build
  .\scripts\build.ps1 -SkipTests      # skip the pytest suite
#>
param([switch]$SkipTests, [switch]$SkipOnefile, [switch]$SkipInstaller)
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
Set-Location $root
$py = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path $py)) { throw "Virtual environment missing: python -m venv .venv; .venv\Scripts\pip install -r requirements-dev.txt" }

function Step($name) { Write-Host "`n==> $name" -ForegroundColor Green }
function Check($what) { if ($LASTEXITCODE -ne 0) { throw "$what failed (exit $LASTEXITCODE)" } }

Step 'Branding assets'; & $py scripts\make_assets.py; Check 'assets'
Step 'Licences';        & $py scripts\collect_licenses.py | Out-Null; Check 'licences'
Step 'Bundle (Tesseract runtime, version info)'; & $py scripts\prepare_bundle.py; Check 'bundle'

if (-not $SkipTests) {
  Step 'Test suite'; & $py -m pytest -p no:cacheprovider -o addopts="" -q; Check 'tests'
}

Step 'PyInstaller one-folder'
Remove-Item Env:ZF_ONEFILE -ErrorAction SilentlyContinue
& $py -m PyInstaller ZeroFigure.spec --noconfirm --clean --workpath build\pyi-onedir --distpath dist; Check 'PyInstaller one-folder'

Step 'Portable ZIP'; & $py scripts\make_portable.py; Check 'portable'

if (-not $SkipOnefile) {
  Step 'PyInstaller single-file'
  $env:ZF_ONEFILE = '1'
  & $py -m PyInstaller ZeroFigure.spec --noconfirm --clean --workpath build\pyi-onefile --distpath build\onefile; Check 'PyInstaller single-file'
  Remove-Item Env:ZF_ONEFILE
  Copy-Item build\onefile\ZeroFigure.exe dist\ZeroFigure.exe -Force
}

if (-not $SkipInstaller) {
  Step 'Installer engine (Inno Setup core package)'
  $iscc = @("$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe", "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
            "$env:ProgramFiles\Inno Setup 6\ISCC.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
  if (-not $iscc) { throw 'Inno Setup 6 (ISCC.exe) not found' }
  $ver = & $py -c "import sys; sys.path.insert(0,'src'); import zerofigure; print(zerofigure.__version__)"
  & $iscc /Qp "/DAppVersion=$ver" installer\ZeroFigure.iss; Check 'Inno Setup'
  Step 'Animated setup front-end -> dist\installer'
  & $py installer\setup_ui\make_manifest.py; Check 'setup manifest'
  & $py -m PyInstaller installer\ZeroFigureSetup.spec --noconfirm --clean --workpath build\pyi-setup --distpath dist\installer; Check 'setup front-end'
  Remove-Item dist\ZeroFigure_Setup.exe -ErrorAction SilentlyContinue   # the installer now lives in dist\installer
}

Step 'Self-tests of packaged executables'
$targets = @('dist\ZeroFigure\ZeroFigure.exe')
if (-not $SkipOnefile) { $targets += 'dist\ZeroFigure.exe' }
foreach ($exe in $targets) {
  $report = Join-Path $root ("build\selftest_" + ($exe -replace '[\\.:]', '_') + ".json")
  $p = Start-Process -FilePath $exe -ArgumentList @('--selftest', "`"$report`"") -Wait -PassThru
  if ($p.ExitCode -ne 0) { throw "Self-test failed for $exe (see $report)" }
  Write-Host "  $exe self-test passed"
}

Step 'Artifacts'
Get-ChildItem dist -File -Recurse -Depth 1 | Where-Object { $_.DirectoryName -notlike '*\dist\ZeroFigure*' } |
  ForEach-Object { '{0,-40} {1,8:N1} MB' -f ($_.FullName.Substring((Resolve-Path dist).Path.Length + 1)), ($_.Length / 1MB) }
