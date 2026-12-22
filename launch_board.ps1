param(
    [switch]$NoBrowser
)

$ErrorActionPreference = "Stop"

$RepoRoot = if ($PSScriptRoot) { $PSScriptRoot } else { (Get-Location).Path }
$PythonExe = Join-Path $RepoRoot ".venv\Scripts\python.exe"
$DbPath = Join-Path $RepoRoot "nexus_board.db"
$BoardUrl = "http://127.0.0.1:8765"
$StateUrl = "$BoardUrl/api/state"
$LogOut = Join-Path $RepoRoot "nexus_board.stdout.log"
$LogErr = Join-Path $RepoRoot "nexus_board.stderr.log"

function Test-BoardReady {
    param([string]$Url)
    try {
        $req = [System.Net.HttpWebRequest]::Create($Url)
        $req.Method = "GET"
        $req.Timeout = 1500
        $req.Proxy = $null
        $resp = $req.GetResponse()
        $code = [int]$resp.StatusCode
        $resp.Close()
        return ($code -eq 200)
    } catch {
        return $false
    }
}

if (-not (Test-Path $PythonExe)) {
    throw "Python runtime not found: $PythonExe"
}

$AlreadyRunning = Test-BoardReady -Url $StateUrl
if (-not $AlreadyRunning) {
    $Args = @(
        "-m", "nexus_agent.cli", "board",
        "--host", "127.0.0.1",
        "--port", "8765",
        "--db", $DbPath,
        "--working-dir", $RepoRoot
    )
    Start-Process -FilePath $PythonExe `
        -ArgumentList $Args `
        -WorkingDirectory $RepoRoot `
        -WindowStyle Hidden `
        -RedirectStandardOutput $LogOut `
        -RedirectStandardError $LogErr | Out-Null

    $Ready = $false
    for ($i = 0; $i -lt 40; $i++) {
        Start-Sleep -Milliseconds 250
        if (Test-BoardReady -Url $StateUrl) {
            $Ready = $true
            break
        }
    }
    if (-not $Ready) {
        throw "NexusAgent Central Mission Control did not become ready at $StateUrl within 10s. Check $LogErr"
    }
}

if (-not $NoBrowser) {
    Start-Process $BoardUrl | Out-Null
}

Write-Output "NexusAgent Central Mission Control ready at $BoardUrl (already_running=$AlreadyRunning)"
