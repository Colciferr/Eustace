& {
  # Installs Eustace for your account and starts it. No admin rights needed. Safe to paste again.
  $ErrorActionPreference = "Continue"
  $dir = Join-Path $HOME ".eustace"
  $log = Join-Path $dir "install.log"
  New-Item -ItemType Directory -Force $dir | Out-Null
  Set-Content $log ("Eustace install " + (Get-Date -Format s) + ", PowerShell " + $PSVersionTable.PSVersion)
  function Say($text, $color) { Write-Host $text -ForegroundColor $color; Add-Content $log $text }
  function Give-Up($text) {
    Say "[!!] $text" "Red"
    try { Get-Content $log -Raw | Set-Clipboard; $copied = " It is on your clipboard now: paste it into a message." } catch { }
    Say "     What happened is written in $log.$copied" "Gray"
    Say "     Send it to the person who gave you these lines." "Gray"
  }
  function Python-At($exe, $pre) {
    if (-not (Get-Command $exe -ErrorAction SilentlyContinue)) { return }
    try { $out = & $exe @pre -c "import sys; print('%d.%d|%s' % (sys.version_info[0], sys.version_info[1], sys.executable))" 2>$null } catch { return }
    if ($LASTEXITCODE -eq 0 -and "$out" -match "^(\d+\.\d+)\|(.+)$") { [pscustomobject]@{ V = [version]$Matches[1]; P = $Matches[2].Trim() } }
  }
  function Find-Python {
    $found = @(Python-At "py" @("-3"); Python-At "python" @())
    $found += @(Get-ChildItem "$env:LOCALAPPDATA\Programs\Python\Python3*\python.exe", "$env:LOCALAPPDATA\Python\pythoncore-3*\python.exe",
      "$env:ProgramFiles\Python3*\python.exe" -ErrorAction SilentlyContinue | ForEach-Object { Python-At $_.FullName @() })
    foreach ($p in $found) { Add-Content $log "Python $($p.V) at $($p.P)" }
    $found | Where-Object { $_.V -ge [version]"3.11" } | Sort-Object V -Descending | Select-Object -First 1
  }
  $last = @{ said = @() }
  function Step($what, $command) {
    Say "[..] $what" "Yellow"
    $last.said = @(& $command 2>&1 | ForEach-Object { "$_" })
    Add-Content $log $last.said
    $LASTEXITCODE -eq 0
  }
  function Why {
    $all = $last.said -join "`n"
    if ($all -match "CERTIFICATE_VERIFY_FAILED|SSLError|SSLCertVerificationError") {
      "This network checks secure connections with its own certificate, and Python here does not trust it." }
    elseif ($all -match "timed out|Timeout|Max retries|Connection (reset|aborted|refused)|ProxyError|getaddrinfo|NewConnectionError") {
      "The download from the Python package index (pypi.org) did not get through. Paste the lines again in a few minutes: finished downloads are kept, so each try gets further." }
    elseif ($all -match "No matching distribution|Could not find a version") {
      "The Python package index was reached but offered nothing that fits. The network here may be filtering it." }
    elseif ($all -match "Access is denied|PermissionError|WinError 5|WinError 32|being used by another process") {
      "Windows would not let a file be replaced. Close every Eustace window and paste the lines again." }
    else { "The step failed for a reason this check does not know." }
  }

  $python = Find-Python
  $stuck = $false
  if (-not $python -and (Get-Command winget -ErrorAction SilentlyContinue)) {
    # winget is given 10 minutes. An installer that waits for an administrator prompt that never appears would
    # otherwise hold the window forever. --disable-interactivity stops winget's own questions; an older winget
    # that does not know the flag would refuse the whole command, so it is passed only when winget lists it.
    $limit = if ("$env:EUSTACE_WINGET_SECONDS" -match "^\d+$") { [int]$env:EUSTACE_WINGET_SECONDS } else { 600 }  # tests set it shorter
    $wargs = "install -e --id Python.Python.3.15 --scope user --accept-package-agreements --accept-source-agreements"
    if ("$(winget install --help 2>&1)" -match "--disable-interactivity") { $wargs += " --disable-interactivity" }
    Say "[..] No Python 3.11 or newer on this PC. Installing Python for your account (winget, up to 10 minutes)..." "Yellow"
    $wout = Join-Path $dir "winget.log"
    Add-Content $log "winget $wargs"
    try {
      $w = Start-Process (Get-Command winget).Source -ArgumentList $wargs -NoNewWindow -PassThru -RedirectStandardOutput $wout -RedirectStandardError "$wout.err"
      $null = $w.Handle  # without this, Windows PowerShell can lose the exit code
      if (-not $w.WaitForExit($limit * 1000)) {
        $stuck = $true
        & (Join-Path $env:SystemRoot "System32\taskkill.exe") /T /F /PID $w.Id *> $null
        Add-Content $log "winget was still running after $limit seconds and was stopped."
      } elseif ($w.ExitCode -ne 0) { Say "[..] winget could not install it (code $($w.ExitCode))." "Gray" }
    } catch { Add-Content $log "winget did not start: $_" }
    foreach ($f in $wout, "$wout.err") { if (Test-Path $f) { Add-Content $log (Get-Content $f -Raw); Remove-Item $f -ErrorAction SilentlyContinue } }
    if (-not $stuck) {
      $env:PATH = [Environment]::GetEnvironmentVariable("PATH", "Machine") + ";" + [Environment]::GetEnvironmentVariable("PATH", "User")
      $python = Find-Python
    }
  }
  if (-not $python) {
    $why = "Eustace needs Python 3.11 or newer, and this PC has none."
    if ($stuck) { $why = "Installing Python stopped after 10 minutes, most likely waiting for an administrator prompt that never appeared." }
    Give-Up "$why Install Python from the Software Center (or python.org), then paste these lines again."
    return
  }
  $py = $python.P
  Say "[ok] Python $($python.V)" "Green"

  # slow networks that scan downloads need more patience than pip has by itself
  $net = @("--timeout", "180", "--retries", "10", "--disable-pip-version-check")
  & $py -m pipx --version *> $null
  if ($LASTEXITCODE -ne 0) {
    if (-not (Step "Getting pipx, the installer Eustace uses..." { & $py -m pip install --user --quiet @net pipx })) {
      Give-Up ("Could not get pipx. " + (Why)); return }
  }
  $venvs = "$(& $py -m pipx environment --value PIPX_LOCAL_VENVS 2>$null | Select-Object -Last 1)".Trim()
  if (-not $venvs) { Give-Up "pipx is installed but does not answer."; return }
  if (Test-Path (Join-Path $venvs "genai-cli")) {
    Step "Removing an older install of Eustace (your settings are kept)..." { & $py -m pipx uninstall genai-cli } | Out-Null
  }
  # An Eustace that works is updated in place, so a download that fails leaves it as it was. Anything else
  # (none yet, or one that no longer starts) is installed from nothing.
  $run = Join-Path $venvs "eustace\Scripts\python.exe"
  $have = ""
  if (Test-Path $run) { $have = "$(& $run -P -m cli --version 2>&1 | Select-Object -Last 1)" }
  if ($have -match "^Eustace v") {
    if (-not (Step "$have is here. Looking for a newer one..." {
        & $py -m pipx upgrade "--pip-args=--timeout 180 --retries 10" eustace })) {
      Give-Up ("Could not update Eustace. " + (Why) + " $have is still installed and unchanged."); return
    }
  } elseif (-not (Step "Installing Eustace. This downloads its parts and can take a few minutes..." {
      & $py -m pipx install --force --python $py "--pip-args=--timeout 180 --retries 10" eustace })) {
    Give-Up ("Could not install Eustace. " + (Why)); return
  }
  $version = "$(& $run -P -m eustace --version 2>&1 | Select-Object -Last 1)"
  Add-Content $log "Installed: $version ($run)"
  if ($version -notmatch "^Eustace v") {
    Give-Up "Eustace was installed but does not start: $version"; return
  }
  Say "[ok] $version is installed. Starting it..." "Green"
  & $run -P -m eustace
}

