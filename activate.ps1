<#
Create (if needed) and activate the project virtualenv, then install requirements.txt (Windows).
Use:  . .\activate.ps1     (dot-sourcing keeps the venv active in your shell)
 or:  .\activate.ps1       (sets up the venv only)
Set $env:PYTHON to choose the interpreter; the default is the 'py -3' launcher, else 'python'.
If scripts are blocked:  Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
#>

function _HolchinSetup {
    $dir = $PSScriptRoot
    $venv = Join-Path $dir '.venv'
    $vpy = Join-Path $venv 'Scripts\python.exe'
    $req = Join-Path $dir 'requirements.txt'

    if (-not (Test-Path $vpy)) {
        if (Test-Path (Join-Path $venv 'bin')) {
            Write-Error "$venv was made on Linux/macOS (e.g. via WSL). Delete it and run this again."
            return 1
        }
        # Pick a Python 3.9+ to build the venv from. 'python' may be the Microsoft Store stub, so
        # each candidate is tested by actually running it.
        $candidates = @()
        if ($env:PYTHON) { $candidates += , @($env:PYTHON) }
        else { $candidates += , @('py', '-3'); $candidates += , @('python') }
        $py = $null
        foreach ($c in $candidates) {
            $exe = $c[0]; $pre = @($c | Select-Object -Skip 1)
            if (-not (Get-Command $exe -ErrorAction SilentlyContinue)) { continue }
            & $exe @pre -c 'import sys; sys.exit(sys.version_info < (3, 9))' 2>$null
            if ($LASTEXITCODE -eq 0) { $py = $c; break }
        }
        if (-not $py) {
            Write-Error 'Python 3.9+ not found. Install it from https://www.python.org (or set $env:PYTHON to python.exe).'
            return 1
        }
        Write-Host "Creating virtualenv in $venv ..."
        $exe = $py[0]; $pre = @($py | Select-Object -Skip 1)
        & $exe @pre -m venv $venv | Out-Host
        if ($LASTEXITCODE -ne 0) { Write-Error 'could not create venv'; return 1 }
    }

    . (Join-Path $venv 'Scripts\Activate.ps1')

    # Only install when requirements.txt lists real packages (ignores comments/blank lines).
    if ((Test-Path $req) -and (Get-Content $req | Where-Object { $_ -notmatch '^\s*(#|$)' })) {
        & $vpy -m pip install --quiet --disable-pip-version-check -r $req | Out-Host
        if ($LASTEXITCODE -ne 0) { Write-Error 'pip install failed'; return 1 }
        Write-Host 'Installed requirements.txt'
    }
    Write-Host "Virtualenv ready: $(& $vpy --version) at $venv"
    return 0
}

$_holchinRc = _HolchinSetup
Remove-Item Function:\_HolchinSetup
if ($MyInvocation.InvocationName -ne '.') {
    if ($_holchinRc -eq 0) { Write-Host "Tip: run '. .\activate.ps1' to keep the venv active in this shell." }
    exit $_holchinRc
}
Remove-Variable _holchinRc
