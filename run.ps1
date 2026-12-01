<#
Launch the Holchin Estimator web UI (Windows).
Usage: .\run.ps1 [project.yaml] [--port N] [--host H] [--no-browser]
Defaults to examples\sample.yaml when no project file is given.
#>
$py = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'

# Set up the venv if it's missing, or if its dependencies aren't installed yet (e.g. after a new
# package was added to requirements.txt).
$ready = $false
if (Test-Path $py) {
    & $py -c 'import yaml, jinja2, markdown_it, fastapi, uvicorn, numpy' 2>$null
    $ready = ($LASTEXITCODE -eq 0)
}
if (-not $ready) {
    & (Join-Path $PSScriptRoot 'activate.ps1')
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}

$argv = @($args)
if ($argv.Count -eq 0 -or "$($argv[0])".StartsWith('-')) {
    $argv = @(Join-Path $PSScriptRoot 'examples\sample.yaml') + $argv
}
Push-Location $PSScriptRoot
try { & $py -m holchin @argv } finally { Pop-Location }
exit $LASTEXITCODE
