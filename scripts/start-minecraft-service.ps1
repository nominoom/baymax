# Start-Minecraft-Service.ps1
# Boot-safe wrapper around existing C:\MinecraftServer\run.bat (preserves -Xms4G/-Xmx16G and NeoForge args).
param(
    [string]$ServerDir = "C:\MinecraftServer",
    [string]$LaunchScript = "run.bat",
    [switch]$NoWatchdog,
    [int]$MaxRestarts = 3,
    [int]$CooldownSeconds = 60
)

$ErrorActionPreference = "Stop"
$LogDir = "C:\Baymax\logs"
$DataDir = "C:\Baymax\data"
New-Item -ItemType Directory -Force -Path $LogDir, $DataDir | Out-Null
$StartupLog = Join-Path $LogDir "minecraft-startup.log"
$IntentionalStopFlag = Join-Path $DataDir "minecraft_server_intentional_stop.json"

function Write-BootLog([string]$Msg, [string]$Level = "INFO") {
    $line = "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') | $Level | $Msg"
    Add-Content -Path $StartupLog -Value $line -ErrorAction SilentlyContinue
    Write-Host $line
}

function Get-McJavaProcess {
    $norm = [System.IO.Path]::GetFullPath($ServerDir).ToLowerInvariant()
    Get-CimInstance Win32_Process -Filter "Name LIKE 'java%.exe'" -ErrorAction SilentlyContinue | Where-Object {
        $cmd = ($_.CommandLine | Out-String).ToLowerInvariant()
        ($cmd -like "*$norm*" -or $cmd -like "*neoforge*" -or $cmd -like "*user_jvm_args*")
    }
}

# Pre-flight dependency checks with retry (Java & disk availability at early Windows boot)
$ScriptPath = Join-Path $ServerDir $LaunchScript
$JavaFound = $false
for ($i = 1; $i -le 5; $i++) {
    $adoptiumJdk = "C:\Program Files\Eclipse Adoptium\jdk-21.0.13.9-hotspot\bin"
    if ((Test-Path $adoptiumJdk) -and ($env:PATH -notlike "*$adoptiumJdk*")) {
        $env:PATH = "$adoptiumJdk;$env:PATH"
    }
    $javaCmd = Get-Command java.exe -ErrorAction SilentlyContinue
    if ((Test-Path $ScriptPath) -and $javaCmd) {
        $JavaFound = $true
        break
    }
    Write-BootLog "Waiting for Minecraft dependencies (attempt $i/5)..." "WARN"
    Start-Sleep -Seconds 3
}

if (-not $JavaFound) {
    Write-BootLog "Startup aborted: Missing $ScriptPath or java.exe on PATH." "ERROR"
    exit 1
}

# Duplicate instance guard
$existing = @(Get-McJavaProcess)
if ($existing.Count -gt 0) {
    Write-BootLog "Duplicate start prevented: Minecraft Java already running (PID $($existing[0].ProcessId))." "WARN"
    exit 0
}

# Clear stale intentional stop marker ONLY when explicitly launching service
Remove-Item -Path $IntentionalStopFlag -Force -ErrorAction SilentlyContinue

$restartCount = 0
while ($true) {
    # Re-check duplicate right before launching
    $dup = @(Get-McJavaProcess)
    if ($dup.Count -gt 0) {
        Write-BootLog "Minecraft already active (PID $($dup[0].ProcessId)); supervisor attaching cleanly." "INFO"
        break
    }

    Write-BootLog "Starting Minecraft server via $ScriptPath (nogui) in $ServerDir..."
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = "cmd.exe"
    $psi.Arguments = "/c `"$ScriptPath`" nogui"
    $psi.WorkingDirectory = $ServerDir
    $psi.UseShellExecute = $false
    $psi.RedirectStandardInput = $true
    $psi.CreateNoWindow = $true

    $proc = New-Object System.Diagnostics.Process
    $proc.StartInfo = $psi
    [void]$proc.Start()
    # Close stdin so trailing `pause` inside run.bat never blocks headless recovery
    $proc.StandardInput.Close()
    Write-BootLog "Minecraft launcher started (PID $($proc.Id)). Server logs continue in $ServerDir\logs\latest.log."

    $proc.WaitForExit()
    $code = $proc.ExitCode
    Write-BootLog "Minecraft process exited with code $code." "WARN"

    if ($NoWatchdog) {
        break
    }
    if (Test-Path $IntentionalStopFlag) {
        Write-BootLog "Intentional shutdown flag detected ($IntentionalStopFlag); skipping auto-recovery." "INFO"
        break
    }
    if ($code -eq 0) {
        Write-BootLog "Clean exit (code 0); stopping supervisor without restart." "INFO"
        break
    }

    $restartCount++
    if ($restartCount -gt $MaxRestarts) {
        Write-BootLog "Bounded crash recovery exhausted ($MaxRestarts attempts). Manual inspection required." "ERROR"
        break
    }
    Write-BootLog "Crash recovery $restartCount/$MaxRestarts scheduled after ${CooldownSeconds}s cooldown..." "WARN"
    Start-Sleep -Seconds $CooldownSeconds
}
