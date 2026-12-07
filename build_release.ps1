# Makes dist\AtlasDataExtractor-win64.zip: this folder plus Python 3.12 (python.org embeddable) and the packages,
# so the people who download it need nothing installed.
#   powershell -ExecutionPolicy Bypass -File build_release.ps1 [-Python <path to a Python 3.12 with pip>]
param([string]$Python = "py")
$ErrorActionPreference = "Stop"
$here = $PSScriptRoot
$ver = "3.12.10"
$dl = Join-Path $here "build\dl"
$out = Join-Path $here "build\AtlasDataExtractor"
$zip = Join-Path $dl "python-$ver-embed-amd64.zip"
New-Item -ItemType Directory -Force $dl | Out-Null
if (-not (Test-Path $zip)) {
    Invoke-WebRequest "https://www.python.org/ftp/python/$ver/python-$ver-embed-amd64.zip" -OutFile $zip
}
if (Test-Path $out) { Remove-Item -Recurse -Force $out }
New-Item -ItemType Directory -Force $out | Out-Null

Expand-Archive $zip (Join-Path $out "python")
$pth = Join-Path $out "python\python312._pth"
Set-Content $pth -Encoding ascii -Value @("python312.zip", ".", "Lib\site-packages", "import site")

$site = Join-Path $out "python\Lib\site-packages"
$pyArgs = @()
if ($Python -eq "py") { $pyArgs = @("-3.12") }
# pymupdf 2.x pulls in an AI layout add-on (onnxruntime etc., ~100 MB) the extractor never uses; numpy it does need (tables)
$reqs = @(Get-Content (Join-Path $here "requirements.txt") | Where-Object { $_ -and $_ -notmatch "^pymupdf" })
$mupdf = @(Get-Content (Join-Path $here "requirements.txt") | Where-Object { $_ -match "^pymupdf" })
& $Python @pyArgs -m pip install --disable-pip-version-check --no-compile -q --target $site @reqs
if ($LASTEXITCODE -ne 0) { throw "pip install failed" }
& $Python @pyArgs -m pip install --disable-pip-version-check --no-compile -q --no-deps --target $site @mupdf
if ($LASTEXITCODE -ne 0) { throw "pip install pymupdf failed" }

foreach ($item in @("app", "Atlas Data Extractor.bat", "Install.bat", "README.md", "requirements.txt", "LICENSE")) {
    if (Test-Path (Join-Path $here $item)) { Copy-Item -Recurse (Join-Path $here $item) $out }
}
Get-ChildItem $out -Recurse -Directory -Filter "__pycache__" | Remove-Item -Recurse -Force

$dist = Join-Path $here "dist"
New-Item -ItemType Directory -Force $dist | Out-Null
$final = Join-Path $dist "AtlasDataExtractor-win64.zip"
if (Test-Path $final) { Remove-Item $final }
# shutil, not Compress-Archive: PowerShell 5 writes backslash paths that other unzip tools reject
& $Python @pyArgs -c "import shutil,sys; shutil.make_archive(*sys.argv[1:])" ($final -replace ".zip$", "") zip (Join-Path $here "build") AtlasDataExtractor
"Built $final ($([math]::Round((Get-Item $final).Length / 1MB)) MB)"
