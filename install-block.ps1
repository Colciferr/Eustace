& {
  # Installs Eustace for your account and starts it. No admin rights needed. Safe to paste again.
  $ErrorActionPreference = "Continue"
  # Install-Eustace.cmd (installer/install_file.py) carries these same lines for a double click and names itself
  # here, so that "again" is said the way this run was started. The name is not passed on to what is started.
  $again = "Paste the lines again"
  $given = "these lines"
  if ($env:EUSTACE_INSTALL_FILE) { $again = "Double-click the install file again"; $given = "this file"; Remove-Item Env:EUSTACE_INSTALL_FILE }
  # The account's own folder, where Eustace keeps its settings folder. Not $HOME: on a PC with a home drive on
  # the network Windows PowerShell's $HOME is that drive, and the log would be written where Eustace never looks.
  $dir = Join-Path $env:USERPROFILE ".eustace"
  $log = Join-Path $dir "install.log"
  New-Item -ItemType Directory -Force $dir | Out-Null
  Set-Content $log ("Eustace install " + (Get-Date -Format s) + ", PowerShell " + $PSVersionTable.PSVersion + ", " + $ExecutionContext.SessionState.LanguageMode)
  function Say($text, $color) { Write-Host $text -ForegroundColor $color; Add-Content $log $text }
  function Give-Up($text) {
    Say "[!!] $text" "Red"
    try { Get-Content $log -Raw | Set-Clipboard; $copied = " It is on your clipboard now: paste it into a message." } catch { }
    Say "     What happened is written in $log.$copied" "Gray"
    Say "     Send it to the person who gave you $given." "Gray"
    # the clipboard held the pasted lines until now; pasting again would paste the report into PowerShell
    if ($copied -and $given -eq "these lines") { Say "     To try again, copy the lines again first: your clipboard now holds the report." "Gray" }
  }
  function Python-At($exe, $pre) {
    if (-not (Get-Command $exe -ErrorAction SilentlyContinue)) { return }
    try { $out = & $exe @pre -c "import sys; print('%d.%d|%s' % (sys.version_info[0], sys.version_info[1], sys.executable))" 2>$null } catch { return }
    # Select-Object makes the answer: a PC in Constrained Language Mode refuses [pscustomobject] and New-Object
    if ($LASTEXITCODE -eq 0 -and "$out" -match "^(\d+\.\d+)\|(.+)$") {
      $v = [version]$Matches[1]; $at = $Matches[2].Trim()
      "" | Select-Object @{ Name = "V"; Expression = { $v } }, @{ Name = "P"; Expression = { $at } }
    }
  }
  function Find-Python {
    $found = @(Python-At "py" @("-3"); Python-At "python" @())
    $found += @(Get-ChildItem "$env:LOCALAPPDATA\Programs\Python\Python3*\python.exe", "$env:LOCALAPPDATA\Python\pythoncore-3*\python.exe",
      "$env:ProgramFiles\Python3*\python.exe" -ErrorAction SilentlyContinue | ForEach-Object { Python-At $_.FullName @() })
    foreach ($p in $found) { Add-Content $log "Python $($p.V) at $($p.P)" }
    $state.pythons = @($found)
    # Not the Microsoft Store's Python: Windows gives it a registry of its own, so the PATH entry, the font and
    # the Settings entry Eustace writes would land where nothing else looks. And the newest that Eustace's tests
    # run on, not the newest there is: a Python newer than that may have no build of a library yet.
    $mine = @($found | Where-Object { $_.V -ge [version]"3.11" -and $_.P -notmatch "\\WindowsApps\\" })
    $state.newer = @($mine | Where-Object { $_.V -gt [version]"3.15" } | Sort-Object V | Select-Object -First 1)
    $mine | Where-Object { $_.V -le [version]"3.15" } | Sort-Object V -Descending | Select-Object -First 1
  }
  function Fetch($url, $file) {
    $ProgressPreference = "SilentlyContinue"
    try { [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor 3072 } catch { }  # TLS 1.2; refused, harmlessly, in Constrained Language Mode
    try { Invoke-WebRequest -Uri $url -OutFile $file -UseBasicParsing -ErrorAction Stop; return $true } catch { Add-Content $log "$url : $_" }
    $curl = Join-Path $env:SystemRoot "System32\curl.exe"
    if (-not (Test-Path $curl)) { return $false }
    Add-Content $log ("curl: " + "$(& $curl -fsSL --retry 2 --connect-timeout 20 -o $file $url 2>&1)")
    $LASTEXITCODE -eq 0
  }
  function Saved-Path {
    # The PATH as the registry has it now. Read with a cmdlet: Constrained Language Mode refuses [Environment]::
    $machine = (Get-ItemProperty "HKLM:\SYSTEM\CurrentControlSet\Control\Session Manager\Environment" -ErrorAction SilentlyContinue).Path
    $mine = (Get-ItemProperty "HKCU:\Environment" -ErrorAction SilentlyContinue).Path
    if ("$machine$mine") { "$machine;$mine" } else { $env:PATH }
  }
  $state = @{ blocked = $false; pythons = @(); newer = @() }
  function Unpack-Python {
    # Python without an installer: python.org publishes each release as a plain archive on nuget.org. Locked-down
    # PCs often refuse the python.org installer ("Bad Image ... 0xc0e90002") yet let the signed python.exe run.
    $cpu = if ($env:PROCESSOR_ARCHITEW6432) { $env:PROCESSOR_ARCHITEW6432 } else { $env:PROCESSOR_ARCHITECTURE }
    $package = @{ AMD64 = "python"; ARM64 = "pythonarm64" }["$cpu"]
    if (-not $package) { Add-Content $log "No Python archive for a $cpu PC."; return }
    $feed = if ($env:EUSTACE_PYTHON_FEED) { $env:EUSTACE_PYTHON_FEED } else { "https://api.nuget.org/v3-flatcontainer" }  # tests set it
    $target = Join-Path $env:LOCALAPPDATA "Programs\Python\Python314-eustace"  # Find-Python looks here
    $work = Join-Path $env:LOCALAPPDATA "Programs\Python\eustace-download"
    try {
      Remove-Item $work, $target -Recurse -Force -ErrorAction SilentlyContinue
      New-Item -ItemType Directory -Force $work -ErrorAction Stop | Out-Null
      $release = "3.14.10"  # used when the list of releases cannot be read; otherwise the newest 3.14
      if (Fetch "$feed/$package/index.json" "$work\index.json") {
        $newest = (Get-Content "$work\index.json" -Raw | ConvertFrom-Json).versions | Where-Object { $_ -match "^3\.14\.\d+$" } |
          Sort-Object { [version]$_ } | Select-Object -Last 1
        if ($newest) { $release = $newest }
      }
      if (-not (Fetch "$feed/$package/$release/$package.$release.nupkg" "$work\python.zip")) { Say "[..] The download did not get through." "Gray"; return }
      Expand-Archive -Path "$work\python.zip" -DestinationPath "$work\x" -Force -ErrorAction Stop
      # only what the Python Software Foundation signed is kept; whether this PC lets it run is tested next
      $signed = Get-AuthenticodeSignature "$work\x\tools\python.exe" -ErrorAction Stop
      Add-Content $log "Python $release from $feed, signature $($signed.Status), $($signed.SignerCertificate.Subject)"
      # Valid is Windows' own word for: signed, unaltered, and by a signer this PC trusts. Anything else is refused.
      if ("$($signed.Status)" -ne "Valid" -or "$($signed.SignerCertificate.Subject)" -notmatch "O=Python Software Foundation") {
        Say "[..] Windows does not confirm the download as signed by the Python Software Foundation; not using it." "Gray"; return
      }
      Move-Item "$work\x\tools" $target -ErrorAction Stop
      if (Python-At "$target\python.exe" @()) { return $true }
      $state.blocked = $true
      Add-Content $log "The unpacked Python would not run: $($Error[0])"
      Remove-Item $target -Recurse -Force -ErrorAction SilentlyContinue
    } catch { Add-Content $log "Could not unpack Python: $_" } finally { Remove-Item $work -Recurse -Force -ErrorAction SilentlyContinue }
  }
  $last = @{ said = @(); code = 0 }
  function Limit($seconds) { if ("$env:EUSTACE_WAIT_SECONDS" -match "^\d+$") { [int]$env:EUSTACE_WAIT_SECONDS } else { $seconds } }  # tests set it
  function Run($exe, $arguments, $seconds) {
    # Starts a program and waits at most this long. What it prints goes to the log; every 20 seconds the window
    # shows the time so far and the newest line of it, so a slow download does not look like a hang. Returns the
    # exit code, or "stopped" when the time ran out and the program, with everything it started, was ended.
    $out = Join-Path $dir "step.log"
    $code = "not started"
    Add-Content $log "> $exe $arguments"
    try {
      $p = Start-Process $exe -ArgumentList $arguments -NoNewWindow -PassThru -RedirectStandardOutput $out -RedirectStandardError "$out.err" -ErrorAction Stop
      $null = $p.Handle  # read now, or Windows PowerShell loses ExitCode
      $waited = 0
      # Wait-Process and not $p.WaitForExit(): Constrained Language Mode allows cmdlets and reading properties,
      # but no method calls on a process
      while ($true) {
        Wait-Process -InputObject $p -Timeout 20 -ErrorAction SilentlyContinue
        if ($p.HasExited) { break }
        $waited += 20
        if ($waited -ge $seconds) {
          & (Join-Path $env:SystemRoot "System32\taskkill.exe") /T /F /PID $p.Id *> $null
          Wait-Process -InputObject $p -Timeout 5 -ErrorAction SilentlyContinue
          $code = "stopped"
          break
        }
        $newest = "$(Get-Content $out, "$out.err" -Tail 1 -ErrorAction SilentlyContinue | Where-Object { "$_".Trim() } | Select-Object -Last 1)".Trim()
        if ($newest.Length -gt 90) { $newest = $newest.Substring(0, 90) + "..." }
        Write-Host ("     {0}:{1:00} so far. {2}" -f (($waited - $waited % 60) / 60), ($waited % 60), $newest) -ForegroundColor DarkGray
      }
      if ($code -ne "stopped") { $code = $p.ExitCode }
    } catch { Add-Content $log "It did not start: $_" }
    $last.said = @(foreach ($f in $out, "$out.err") { if (Test-Path $f) { Get-Content $f; Remove-Item $f -ErrorAction SilentlyContinue } })
    Add-Content $log (@($last.said) + "ended: $code")
    $last.code = $code
    $code
  }
  function Cause {
    $all = $last.said -join "`n"
    if ($all -match "CERTIFICATE_VERIFY_FAILED|SSLError|SSLCertVerificationError") { "certificate" }
    elseif ($last.code -eq "stopped") { "stopped" }
    elseif ($all -match "timed out|ReadTimeout|ConnectTimeout|TimeoutError|Max retries|Connection (reset|aborted|refused)|ProxyError|getaddrinfo|NewConnectionError") { "network" }
    elseif ($all -match "No matching distribution|Could not find a version") { "nothing" }
    elseif ($all -match "Access is denied|PermissionError|WinError 5|WinError 32|being used by another process") { "locked" }
  }
  function Why {
    switch (Cause) {
      "certificate" { "This network checks secure connections with its own certificate, and Python here does not trust it." }
      "stopped" { "It had not finished in the time allowed and was stopped. The network here may be holding downloads back. " +
        "${again}: finished downloads are kept, so each try gets further." }
      "network" { "The download from the Python package index (pypi.org) did not get through in three tries. " +
        "$again in a few minutes: finished downloads are kept, so each try gets further." }
      "nothing" { "The Python package index was reached but offered nothing that fits. The network here may be filtering it." }
      "locked" { "Windows would not let a file be replaced. Close every Eustace window. $again." }
      default { "The step failed for a reason this check does not know." }
    }
  }
  function Step($what, $arguments, $minutes) {
    # One step of the install, run with the Python that was found (-u: its lines arrive as they are written),
    # up to three times: pip keeps what arrived, so each try gets further. On the first try pipx is told to set
    # up its own pip from the copy inside Python and not to download it again, a download that filtered networks
    # refuse; if that try fails, the next ones let pipx download it. pipx shows a summary and keeps pip's own
    # words in its log folder, so after a failure the end of those is added to the log and to what Cause reads.
    # A Python whose own pip is older than pipx accepts makes the first try fail with "must be at least version",
    # and leaves pipx a shared folder holding that old pip, which pipx then refuses on every later try without
    # ever replacing it. The folder is removed (pipx makes it again) and pipx is told to download its pip.
    $mine = $env:PIPX_DISABLE_SHARED_LIBS_AUTO_UPGRADE
    $fetch = $mine
    foreach ($try in 2, 3, 4) {
      Say "[..] $what" "Yellow"
      try {
        $env:PIPX_DISABLE_SHARED_LIBS_AUTO_UPGRADE = if ($try -eq 2) { "1" } else { $fetch }
        $code = Run $py "-u $arguments" (Limit ($minutes * 60))
      } finally { $env:PIPX_DISABLE_SHARED_LIBS_AUTO_UPGRADE = $mine }
      if ($code -eq 0) { return $true }
      if ($pipxLogs -and (Test-Path $pipxLogs)) {
        $more = @(Get-ChildItem $pipxLogs -File | Sort-Object LastWriteTime | Select-Object -Last 2 |
          ForEach-Object { "--- $($_.FullName)"; Get-Content $_.FullName -Tail 40 })
        if ($more) { Add-Content $log $more; $last.said += $more }
      }
      if ((Cause) -in "stopped", "nothing", "certificate") { break }
      $what = "That did not work. Trying again (try $try of 3; downloads that finished are kept)..."
      if (($last.said -join " ") -match "must be at\s+least\s+version") {
        $shared = "$(& $py -m pipx environment --value PIPX_SHARED_LIBS 2>$null | Select-Object -Last 1)".Trim()
        if ($shared -and (Test-Path (Join-Path $shared "pyvenv.cfg"))) {
          Add-Content $log "Removing $($shared): its pip is older than pipx accepts"
          Remove-Item $shared -Recurse -Force -ErrorAction SilentlyContinue
        }
        $fetch = "0"
        $what = "The pip inside this Python is older than pipx accepts. pipx will download a newer one for itself (try $try of 3)..."
      }
    }
    $false
  }

  $python = Find-Python
  $stuck = $false
  if (-not $python) {
    Say "[..] No Python that Eustace can use on this PC. Getting one for your account (a 17 MB download)..." "Yellow"
    if (Unpack-Python) { $python = Find-Python }
  }
  if (-not $python -and $state.newer) {
    # better a Python newer than the tests know than no Eustace: if a library has no build for it, pip says so
    $python = $state.newer[0]
    Say "[..] Using Python $($python.V), which is newer than Eustace has been tested with." "Yellow"
  }
  if (-not $python -and -not $state.blocked -and (Get-Command winget -ErrorAction SilentlyContinue)) {
    # The installer is the second try. winget is given 10 minutes: an installer that waits for an administrator
    # prompt that never appears would otherwise hold the window forever. --disable-interactivity stops winget's own questions; an older winget
    # that does not know the flag would refuse the whole command, so it is passed only when winget lists it.
    $wargs = "install -e --id Python.Python.3.14 --scope user --accept-package-agreements --accept-source-agreements"
    if ("$(winget install --help 2>&1)" -match "--disable-interactivity") { $wargs += " --disable-interactivity" }
    Say "[..] Trying the Python installer instead (winget, up to 10 minutes)..." "Yellow"
    $w = Run (Get-Command winget).Source $wargs (Limit 600)
    if ($w -eq "stopped") { $stuck = $true } elseif ($w -ne 0) { Say "[..] winget could not install it ($w)." "Gray" }
    if (-not $stuck) {
      $env:PATH = Saved-Path
      $python = Find-Python
    }
  }
  if (-not $python) {
    $why = "Eustace needs Python 3.11 or newer, and this PC has none."
    if ($stuck) { $why = "Installing Python stopped after 10 minutes, most likely waiting for an administrator prompt that never appeared." }
    if ($state.blocked) { $why = "This PC's security rules do not let a Python run from your own folders." }
    Give-Up "$why Open the Software Center (Start menu), install Python 3.11 or newer from it. $again."
    return
  }
  $py = $python.P
  Say "[ok] Python $($python.V)" "Green"

  # slow networks that scan downloads need more patience than pip has by itself
  $net = "--timeout 180 --retries 10"
  if ($env:PIP_DEFAULT_TIMEOUT -or $env:PIP_RETRIES) { $net = "" }  # the person's own pip settings stand
  & $py -m pipx --version *> $null
  if ($LASTEXITCODE -ne 0) {
    if (-not (Step "Getting pipx, the installer Eustace uses (10 minutes at most)..." "-m pip install --user --disable-pip-version-check $net pipx" 10)) {
      Give-Up ("Could not get pipx. " + (Why)); return }
  }
  $venvs = "$(& $py -m pipx environment --value PIPX_LOCAL_VENVS 2>$null | Select-Object -Last 1)".Trim()
  if (-not $venvs) { Give-Up "pipx is installed but does not answer."; return }
  $pipxLogs = "$(& $py -m pipx environment --value PIPX_LOG_DIR 2>$null | Select-Object -Last 1)".Trim()  # read by Step
  # An Eustace that works is updated in place, so a download that fails leaves it as it was. Anything else
  # (none yet, or one that no longer starts) is installed from nothing.
  $run = Join-Path $venvs "eustace\Scripts\python.exe"
  $have = ""
  if (Test-Path $run) { $have = "$(& $run -P -m cli --version 2>&1 | Select-Object -Last 1)" }
  # An install that was stopped midway leaves a folder pipx does not know, and pipx then refuses to install over it.
  $half = Join-Path $venvs "eustace"
  if ((Test-Path $half) -and -not (Test-Path (Join-Path $half "pipx_metadata.json"))) {
    Add-Content $log "Removing the unfinished install at $half"
    Remove-Item $half -Recurse -Force -ErrorAction SilentlyContinue
  }
  $install = "-m pipx install --force --python `"$py`" `"--pip-args=$net`" eustace"
  if ($have -match "^Eustace v") {
    if (-not (Step "$have is here. Looking for a newer one..." "-m pipx upgrade `"--pip-args=$net`" eustace" 30)) {
      Give-Up ("Could not update Eustace. " + (Why) + " $have is still installed and unchanged."); return
    }
  } elseif (-not (Step "Installing Eustace. This downloads its parts and can take a few minutes (30 at most)..." $install 30)) {
    Give-Up ("Could not install Eustace. " + (Why)); return
  }
  $version = "$(& $run -P -m eustace --version 2>&1 | Select-Object -Last 1)"
  Add-Content $log "Installed: $version ($run)"
  if ($version -notmatch "^Eustace v") {
    Give-Up "Eustace was installed but does not start: $version"; return
  }
  # One Eustace on the PC. A copy installed earlier with plain pip lives in that Python's own packages, not in the
  # folder pipx keeps, so it was not seen above and is still there: "py -m eustace" would start it, and the two
  # copies would take the typed word "eustace" from each other at each start. It is removed with pip, which
  # leaves the settings folder and what the new copy set up alone. A copy that is a developer's folder of source
  # code (an editable install) is not touched. Asked only now, with the new copy seen to work.
  foreach ($p in @($state.pythons | Where-Object { $_.V -ge [version]"3.11" } | Sort-Object P -Unique)) {
    $ask = "import importlib.metadata as m, json; d = m.distribution('eustace'); " +
      "u = json.loads(d.read_text('direct_url.json') or '{}'); print('' if u.get('dir_info', {}).get('editable') else d.version)"
    $old = "$(& $p.P -P -c $ask 2>$null | Select-Object -Last 1)".Trim()
    if ($old -notmatch "^\d+\.\d+") { continue }
    Say "[..] Another copy of Eustace (v$old) is on this PC too, installed another way. Removing it, so that there is one..." "Yellow"
    $gone = Run $p.P "-P -m pip uninstall -y --disable-pip-version-check eustace" (Limit 300)
    if ($gone -eq 0) { Say "[ok] That copy is removed. Your settings are kept." "Green" }
    else { Say "[..] That copy could not be removed. The new one works; $log says why the other stayed." "Gray" }
  }
  Say "[ok] $version is installed. Starting it..." "Green"
  Say "     Next time, start it from the Eustace icon on your Desktop or in the Start menu." "Gray"
  & $run -P -m eustace
}

