# setup.ps1 - installs Eustace for the current user. No admin required.
# Works in Windows PowerShell 5.1 and PowerShell 7.
# Usage:  powershell -ExecutionPolicy Bypass -File .\setup.ps1

$ErrorActionPreference = "Stop"
$here = $PSScriptRoot
if (-not $here) { $here = Split-Path -Parent $MyInvocation.MyCommand.Path }

function Refresh-Path {
    # Installers write PATH to the registry; this process keeps its startup copy until we reload it.
    # Read with a cmdlet: a PC in Constrained Language Mode refuses [Environment]:: and every other .NET call.
    $machine = (Get-ItemProperty "HKLM:\SYSTEM\CurrentControlSet\Control\Session Manager\Environment" -ErrorAction SilentlyContinue).Path
    $mine = (Get-ItemProperty "HKCU:\Environment" -ErrorAction SilentlyContinue).Path
    if ("$machine$mine") { $env:PATH = "$machine;$mine" }
}

# Any Python 3.11 or later will do. This version is installed only when none is found.
# 3.14 because it is the version already running on the locked-down PCs Eustace is handed out on.
$MinPython = [version]"3.11"
$InstallPython = "3.14"
$InstallPythonRelease = "3.14.10"  # unpacked when the list of releases cannot be read; otherwise the newest 3.14

function Get-PythonInfo {
    # Runs one candidate interpreter and returns its version and full path, or nothing if it is missing or broken.
    # (Windows ships a fake python.exe that only opens the Store, so the command existing proves nothing.)
    param([string]$Exe, [string[]]$PreArgs = @())
    if (-not (Get-Command $Exe -ErrorAction SilentlyContinue)) { return }
    $saved = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $out = & $Exe @PreArgs -c "import sys; print('%d.%d|%s' % (sys.version_info[0], sys.version_info[1], sys.executable))" 2>$null
        if ($LASTEXITCODE -eq 0 -and "$out" -match "^(\d+\.\d+)\|(.+)$") {
            # Select-Object makes the answer: Constrained Language Mode refuses [pscustomobject] and New-Object
            $version = [version]$Matches[1]; $path = $Matches[2].Trim()
            return "" | Select-Object @{ Name = "Version"; Expression = { $version } }, @{ Name = "Path"; Expression = { $path } }
        }
    } catch {
    } finally {
        $ErrorActionPreference = $saved
    }
}

function Find-Python {
    # The python on PATH if it is new enough; then the py launcher's newest; then the newest in the usual folders.
    $first = @(Get-PythonInfo "python"; Get-PythonInfo "py" @("-3")) |
        Where-Object { $_ -and $_.Version -ge $MinPython } | Select-Object -First 1
    if ($first) { return $first }
    $folders = @(
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python3*\python.exe")
        (Join-Path $env:LOCALAPPDATA "Python\pythoncore-3*\python.exe")
        (Join-Path $env:ProgramFiles "Python3*\python.exe")
    )
    $found = @(Get-ChildItem $folders -ErrorAction SilentlyContinue | ForEach-Object { Get-PythonInfo $_.FullName })
    return $found | Where-Object { $_ -and $_.Version -ge $MinPython } | Sort-Object Version -Descending | Select-Object -First 1
}

function Get-Download {
    # Fetches one file; returns $true when it arrived. PowerShell's own download first, then curl.exe, which
    # ships with Windows and gets through some proxies the first does not.
    param([string]$Url, [string]$OutFile)
    $ProgressPreference = "SilentlyContinue"  # the progress bar makes Windows PowerShell downloads many times slower
    try { [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor 3072 } catch { }  # TLS 1.2; refused, harmlessly, in Constrained Language Mode
    try { Invoke-WebRequest -Uri $Url -OutFile $OutFile -UseBasicParsing; return $true } catch { }
    $curl = Join-Path $env:SystemRoot "System32\curl.exe"
    if (-not (Test-Path $curl)) { return $false }
    return (Test-Quiet { & $curl -fsSL --retry 2 --connect-timeout 20 -o $OutFile $Url })
}

function Install-UnpackedPython {
    # Puts a Python in this account's folder without running an installer: python.org publishes each release as
    # a plain archive on nuget.org, and unpacking it is all it needs. Locked-down PCs often refuse the python.org
    # installer (its setup window runs from the temporary folder; the "Bad Image ... 0xc0e90002" message is
    # that refusal) while letting the signed python.exe itself run. Returns the Python, or nothing; sets
    # $script:PythonBlocked when the PC refused to run what was unpacked.
    $cpu = if ($env:PROCESSOR_ARCHITEW6432) { $env:PROCESSOR_ARCHITEW6432 } else { $env:PROCESSOR_ARCHITECTURE }
    $package = @{ AMD64 = "python"; ARM64 = "pythonarm64" }["$cpu"]
    if (-not $package) { return }
    $feed = if ($env:EUSTACE_PYTHON_FEED) { $env:EUSTACE_PYTHON_FEED } else { "https://api.nuget.org/v3-flatcontainer" }  # tests set it
    $home3 = Join-Path $env:LOCALAPPDATA "Programs\Python"
    $target = Join-Path $home3 ("Python" + $InstallPython.Replace(".", "") + "-eustace")  # Find-Python looks here
    $work = Join-Path $home3 "eustace-download"
    $saved = $ErrorActionPreference
    $ErrorActionPreference = "Stop"
    try {
        Remove-Item $work, $target -Recurse -Force -ErrorAction SilentlyContinue
        New-Item -ItemType Directory -Force -Path $work | Out-Null
        # the newest release of the wanted series; the pinned one if the list cannot be read
        $release = $InstallPythonRelease
        $index = Join-Path $work "index.json"
        if (Get-Download "$feed/$package/index.json" $index) {
            $series = "^" + [regex]::Escape($InstallPython) + "\.\d+$"
            $newest = (Get-Content $index -Raw | ConvertFrom-Json).versions | Where-Object { $_ -match $series } |
                Sort-Object { [version]$_ } | Select-Object -Last 1
            if ($newest) { $release = $newest }
        }
        $zip = Join-Path $work "python.zip"
        if (-not (Get-Download "$feed/$package/$release/$package.$release.nupkg" $zip)) {
            Write-Host "[..] The download did not get through."
            return
        }
        Expand-Archive -Path $zip -DestinationPath (Join-Path $work "x") -Force
        $tools = Join-Path $work "x\tools"
        # Only what the Python Software Foundation signed is kept. (A signature Windows cannot trace to a root
        # it knows still names its signer; whether the PC lets it run is tested next.)
        $signature = Get-AuthenticodeSignature (Join-Path $tools "python.exe")
        if ("$($signature.Status)" -in "NotSigned", "HashMismatch" -or
            "$($signature.SignerCertificate.Subject)" -notmatch "O=Python Software Foundation") {
            Write-Host "[..] The download is not signed by the Python Software Foundation ($($signature.Status)); not using it."
            return
        }
        Move-Item $tools $target
        $python = Get-PythonInfo (Join-Path $target "python.exe")
        if ($python) { return $python }
        $script:PythonBlocked = $true
        Remove-Item $target -Recurse -Force -ErrorAction SilentlyContinue
    } catch {
        Write-Host "[..] Could not unpack Python: $_"
    } finally {
        $ErrorActionPreference = $saved
        Remove-Item $work -Recurse -Force -ErrorAction SilentlyContinue
    }
}

function Test-Quiet {
    # Runs a native command with its output discarded; returns $true when it exits 0.
    # Windows PowerShell 5.1 wraps redirected stderr in error records, which "Stop" would turn into a
    # script-ending error, so the probe runs under "Continue".
    param([scriptblock]$Command)
    $saved = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $Command *> $null
        return ($LASTEXITCODE -eq 0)
    } catch {
        return $false
    } finally {
        $ErrorActionPreference = $saved
    }
}

# pip gives up on a download after 15 seconds of silence and 5 tries. Networks that scan downloads in transit
# can hold a file longer than that, so allow more unless the user has already chosen their own values.
if (-not $env:PIP_DEFAULT_TIMEOUT) { $env:PIP_DEFAULT_TIMEOUT = "180" }
if (-not $env:PIP_RETRIES) { $env:PIP_RETRIES = "10" }

Write-Host "== Eustace setup ==" -ForegroundColor Cyan
Write-Host "Source: $here"

# 1. Python (any 3.11 or later). When there is none, one is unpacked into this account's folder, which needs no
# installer and no admin rights; winget's installer is the second try.
$PythonBlocked = $false
$python = Find-Python
if (-not $python) {
    Write-Host "[..] No Python 3.11+ found. Getting Python $InstallPython for your account (a 17 MB download)..." -ForegroundColor Yellow
    $python = Install-UnpackedPython
}
if (-not $python -and -not $PythonBlocked -and (Get-Command winget -ErrorAction SilentlyContinue)) {
    Write-Host "[..] Trying the Python $InstallPython installer through winget (user scope)..." -ForegroundColor Yellow
    winget install -e --id "Python.Python.$InstallPython" --scope user --accept-package-agreements --accept-source-agreements
    Refresh-Path
    $python = Find-Python
}
if (-not $python) {
    if ($PythonBlocked) {
        Write-Host "[!!] This PC's security rules do not let a Python run from your own folders." -ForegroundColor Red
    } else {
        Write-Host "[!!] No Python 3.11+ found and it could not be installed automatically." -ForegroundColor Red
    }
    Write-Host "     Open the Software Center (Start menu), install Python 3.11 or later from it, then re-run this script."
    Write-Host "     If the Software Center has no Python, ask your IT help desk for it."
    exit 1
}
$py = $python.Path
Write-Host "[ok] Python $($python.Version) at $py"

# 2. pipx (run through the chosen interpreter, so nothing depends on which python is first on PATH)
if (Test-Quiet { & $py -m pipx --version }) {
    Write-Host "[ok] pipx present"
} else {
    Write-Host "[..] Installing pipx..." -ForegroundColor Yellow
    & $py -m pip install --user --disable-pip-version-check pipx  # pip shows its downloads: a slow one must not look like a hang
    if ($LASTEXITCODE -ne 0 -or -not (Test-Quiet { & $py -m pipx --version })) {
        Write-Host "[!!] Could not install pipx. See output above." -ForegroundColor Red
        exit 1
    }
    # No "pipx ensurepath": it would put the folders of pipx.exe and eustace.exe on the PATH, two starter programs
    # nobody has signed, which some PCs refuse to run. Step 4 sets up "eustace" and "pipx" as typed commands that
    # go through Python instead.
    Write-Host "[ok] pipx installed"
}

# 3. Eustace (install or upgrade)
$venvs = $null
try { $venvs = (& $py -m pipx environment --value PIPX_LOCAL_VENVS 2>$null | Select-Object -Last 1) } catch { }
# An install that was stopped midway leaves a folder pipx does not know, and pipx then refuses to install over it.
if ($venvs) {
    $half = Join-Path "$venvs".Trim() "eustace"
    if ((Test-Path $half) -and -not (Test-Path (Join-Path $half "pipx_metadata.json"))) {
        Remove-Item $half -Recurse -Force -ErrorAction SilentlyContinue
    }
}
Write-Host "[..] Installing eustace from $here (downloads dependencies; can take several minutes) ..." -ForegroundColor Yellow
# pipx is first told to set up its own pip from the copy inside Python and not to download it again, a download
# that filtered networks refuse. If that fails (a Python whose own pip is too old for pipx), pipx may download it.
# A Python whose own pip is older than pipx accepts makes that first try fail with "must be at least version",
# and leaves pipx a shared folder holding the old pip, which pipx refuses from then on without replacing it. So
# the first try's lines are kept as well as shown; on that message the folder is removed (pipx makes it again)
# and pipx is told to download its pip.
$mine = $env:PIPX_DISABLE_SHARED_LIBS_AUTO_UPGRADE
$env:PIPX_DISABLE_SHARED_LIBS_AUTO_UPGRADE = "1"
$ErrorActionPreference = "Continue"  # Windows PowerShell would otherwise end the script on pipx's first line to stderr
& $py -u -m pipx install "$here" --force --python "$py" 2>&1 | ForEach-Object { "$_" } | Tee-Object -Variable said
$failed = $LASTEXITCODE -ne 0
$ErrorActionPreference = "Stop"
$env:PIPX_DISABLE_SHARED_LIBS_AUTO_UPGRADE = $mine
if ($failed) {
    if (($said -join " ") -match "must be at\s+least\s+version") {
        Write-Host "[..] The pip inside this Python is older than pipx accepts. pipx will download a newer one for itself..." -ForegroundColor Yellow
        $shared = $null
        try { $shared = "$(& $py -m pipx environment --value PIPX_SHARED_LIBS 2>$null | Select-Object -Last 1)".Trim() } catch { }
        if ($shared -and (Test-Path (Join-Path $shared "pyvenv.cfg"))) { Remove-Item $shared -Recurse -Force -ErrorAction SilentlyContinue }
        $env:PIPX_DISABLE_SHARED_LIBS_AUTO_UPGRADE = "0"
    } else {
        Write-Host "[..] That did not work. Trying once more..." -ForegroundColor Yellow
    }
    & $py -m pipx install "$here" --force --python "$py"
    $env:PIPX_DISABLE_SHARED_LIBS_AUTO_UPGRADE = $mine
}
if ($LASTEXITCODE -ne 0) {
    Write-Host "[!!] pipx install failed. See output above." -ForegroundColor Red
    Write-Host "     If the error is a timeout, run this script again: finished downloads are cached, so each run gets further."
    exit 1
}

# 4. Star font (your account only, no admin rights), then the typed command. Both run through the install's own
# Python and never through eustace.exe, which some PCs refuse to run (-P: this folder holds a cli.py of its
# own, and Python must take the installed one). The second step checks what typing
# "eustace" does in a new window and, when that would not start this install, sets up a way that does.
# Neither is fatal: the last line below says how to start Eustace either way.
$venvs = $null
try { $venvs = (& $py -m pipx environment --value PIPX_LOCAL_VENVS 2>$null | Select-Object -Last 1) } catch { }
$envPython = $null
if ($venvs) { $envPython = Join-Path "$venvs".Trim() "eustace\Scripts\python.exe" }
$typed = $false
if ($envPython -and (Test-Path $envPython)) {
    & $envPython -P -m eustace --install-font auto
    & $envPython -P -m eustace --fix-start
    $typed = ($LASTEXITCODE -eq 0)
} else {
    Write-Host "[..] Could not find the install's Python to finish setup; run  eustace --install-font  and  eustace --fix-start  later."
    $typed = $true
}

# 5. Global config
$cfg = Join-Path $env:USERPROFILE ".eustace"
New-Item -ItemType Directory -Force -Path $cfg | Out-Null
$prompt = Join-Path $cfg "system_prompt.md"
if (-not (Test-Path $prompt)) {
    Copy-Item (Join-Path $here "system_prompt.md") $prompt
    Write-Host "[ok] Persona written to $prompt (edit it to customize)"
} else {
    Write-Host "[ok] Existing persona kept at $prompt"
}

Write-Host ""
if ($typed) {
    Write-Host "Done. Open a NEW terminal and run:  eustace" -ForegroundColor Green
} else {
    Write-Host "Done. To start Eustace, run the line shown above that begins with &" -ForegroundColor Yellow
}
Write-Host "On first run it asks for your AI service's API address and your API key, and saves both to $cfg\.env"
