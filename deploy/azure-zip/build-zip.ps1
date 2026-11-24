# Builds deploy/azure-zip/out/knighthawk.zip for a zip deployment to Azure App Service (needs Docker Desktop).
#   .\deploy\azure-zip\build-zip.ps1
# Steps: build the one-service image (Dockerfile.single: web pages + backend + packages + model), then pack its files into the zip.
$ErrorActionPreference = "Continue"  # docker writes progress to stderr; failures are caught through $LASTEXITCODE below
$root = Resolve-Path (Join-Path $PSScriptRoot "..\..")
$out = Join-Path $PSScriptRoot "out"
New-Item -ItemType Directory -Force $out | Out-Null
docker build -f "$root\Dockerfile.single" -t knighthawk:single $root
if ($LASTEXITCODE -ne 0) { throw "image build failed" }
docker run --rm --user root -v "${out}:/out" -v "$PSScriptRoot\build_zip.py:/build_zip.py:ro" -v "$PSScriptRoot\startup.sh:/startup.sh:ro" `
  --entrypoint python knighthawk:single /build_zip.py /out/knighthawk.zip /opt/venv/lib/python3.12/site-packages /startup.sh
if ($LASTEXITCODE -ne 0) { throw "zip build failed" }
Write-Host "Done: $out\knighthawk.zip"
