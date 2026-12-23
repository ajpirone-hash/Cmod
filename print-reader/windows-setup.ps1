# Connects the Claude app on Windows to the print reader on a Linux computer, over SSH.
#   Setup, once:  powershell -ExecutionPolicy Bypass -File .\windows-setup.ps1 -Linux name@address
#   Sending PDFs is done by the "Takeoff" entry this adds to the right-click "Send to" menu.
[CmdletBinding(PositionalBinding = $false)]
param(
    [string]$Linux,
    [switch]$Send,
    [Parameter(ValueFromRemainingArguments = $true)][string[]]$Files
)
$ErrorActionPreference = 'Stop'
$far = '.local/bin/print-reader-connector'
$home1 = Join-Path $env:LOCALAPPDATA 'PrintReader'

function Stop-Here($text) { Write-Host $text -ForegroundColor Red; exit 1 }

if ($Send) {
    $Linux = (Get-Content (Join-Path $home1 'linux.txt') -Raw).Trim()
    $bad = 0
    foreach ($f in $Files) {
        $name = [IO.Path]::GetFileNameWithoutExtension($f) -replace '[^A-Za-z0-9._-]+', '-' -replace '^[^A-Za-z0-9]+', ''
        if ([IO.Path]::GetExtension($f) -ne '.pdf' -or -not (Test-Path -LiteralPath $f)) { Write-Host "Skipped, not a PDF: $f"; $bad++; continue }
        if (-not $name) { $name = 'prints' }
        $name = "$name.pdf"
        Write-Host "Sending $name ..."
        scp -q -o BatchMode=yes -- "$f" "${Linux}:.takeoff-incoming-$name"
        if ($LASTEXITCODE -eq 0) { $saved = ssh -T -o BatchMode=yes $Linux "$far --take $name" }
        if ($LASTEXITCODE -ne 0) { Write-Host "Could not send $f" -ForegroundColor Red; $bad++; continue }
        Write-Host "Ready. Tell Claude to use: $saved" -ForegroundColor Green
    }
    if ($bad) { exit 1 }
    exit 0
}

if ($Linux -notmatch '^[A-Za-z0-9_][A-Za-z0-9._-]*@[A-Za-z0-9][A-Za-z0-9.:-]*$') { Stop-Here 'Give the Linux login: -Linux name@address' }
foreach ($c in 'ssh', 'scp', 'ssh-keygen') {
    if (-not (Get-Command $c -ErrorAction SilentlyContinue)) { Stop-Here "Windows is missing $c. Add it in Settings, System, Optional features, OpenSSH Client." }
}

# 1. A login that needs no typing, because the Claude app cannot type a password
ssh -T -o BatchMode=yes -o ConnectTimeout=10 $Linux 'exit 0'
if ($LASTEXITCODE -ne 0) {
    $key = Join-Path (Join-Path $env:USERPROFILE '.ssh') 'id_ed25519'
    if (-not (Test-Path "$key.pub")) {
        Write-Host 'Making a login key. Press Enter at each question.'
        New-Item -ItemType Directory -Force (Split-Path $key) | Out-Null
        ssh-keygen -q -t ed25519 -f $key
    }
    $pub = (Get-Content "$key.pub" -Raw).Trim()
    Write-Host "Type the Linux password when asked."
    ssh -o ConnectTimeout=10 $Linux "umask 077; mkdir -p .ssh; echo '$pub' >> .ssh/authorized_keys"
    ssh -T -o BatchMode=yes -o ConnectTimeout=10 $Linux 'exit 0'
    if ($LASTEXITCODE -ne 0) { Stop-Here 'Could not log in without a password. If your key has a passphrase, start the Windows ssh-agent and add it, then try again.' }
}
$said = ssh -T -o BatchMode=yes $Linux "$far --check"
if ($LASTEXITCODE -ne 0 -or "$said" -ne 'Print reader is ready.') { Stop-Here "The login works, but the print reader does not answer there. Run install.sh on the Linux computer. It said: $said" }

# 2. Tell the Claude app. Everything already in its settings stays, and a copy is kept beside it.
$places = @(Join-Path $env:APPDATA 'Claude')
$places += @(Get-ChildItem (Join-Path (Join-Path $env:LOCALAPPDATA 'Packages') 'Claude_*') -Directory -ErrorAction SilentlyContinue |
    ForEach-Object { [IO.Path]::Combine($_.FullName, 'LocalCache', 'Roaming', 'Claude') } | Where-Object { Test-Path $_ })
$server = [pscustomobject]@{ command = 'ssh'; args = @('-T', '-o', 'BatchMode=yes', '-o', 'ServerAliveInterval=30', $Linux, $far) }
foreach ($p in $places) {
    New-Item -ItemType Directory -Force $p | Out-Null
    $file = Join-Path $p 'claude_desktop_config.json'
    $set = [pscustomobject]@{}
    if ((Test-Path $file) -and (Get-Content $file -Raw)) {
        try { $set = Get-Content $file -Raw -Encoding UTF8 | ConvertFrom-Json } catch { Stop-Here "Left alone, because it is not valid JSON: $file" }
        Copy-Item $file "$file.before-print-reader"
    }
    if (-not $set.mcpServers) { $set | Add-Member -Force mcpServers ([pscustomobject]@{}) }
    $set.mcpServers | Add-Member -Force 'print-reader' $server
    [IO.File]::WriteAllText($file, ($set | ConvertTo-Json -Depth 50))
}

# 3. The right-click entry
New-Item -ItemType Directory -Force $home1 | Out-Null
$me = Join-Path $home1 'windows-setup.ps1'
if ($PSCommandPath -ne $me) { Copy-Item -Force $PSCommandPath $me }
[IO.File]::WriteAllText((Join-Path $home1 'linux.txt'), $Linux)
$menu = [IO.Path]::Combine($env:APPDATA, 'Microsoft', 'Windows', 'SendTo')
New-Item -ItemType Directory -Force $menu | Out-Null
[IO.File]::WriteAllText((Join-Path $menu 'Takeoff.cmd'), "@echo off`r`npowershell -NoProfile -ExecutionPolicy Bypass -File `"%LOCALAPPDATA%\PrintReader\windows-setup.ps1`" -Send %*`r`npause`r`n")

Write-Host 'Done. Close the Claude app completely, from the system tray too, and open it again.' -ForegroundColor Green
