#!/usr/bin/env pwsh
<#
.SYNOPSIS
    Cashew Import Wizard — Docker management script.

.USAGE
    .\manage.ps1 <command>

.COMMANDS
    start       Build (if needed) and start the container
    stop        Stop the container
    restart     Restart the container (no rebuild)
    rebuild     Force full rebuild and restart (use after code changes)
    logs        Stream live logs (Ctrl+C to exit)
    status      Show container status and port
    shell       Open a bash shell inside the running container
    clean       Stop and remove container, network, and image
    deploy      Push image to a remote Docker host (set DOCKER_HOST first)
    pull-model  Pull the Ollama LLM model into the ollama container
    open        Open the wizard in the default browser
#>

param(
    [Parameter(Position=0)]
    [ValidateSet("start","stop","restart","rebuild","logs","status","shell","clean","deploy","pull-model","open","help")]
    [string]$Command = "help",

    # Optional: service filter for 'logs' (wizard | ollama)
    [Parameter(Position=1)]
    [string]$Arg = ''
)

Set-Location $PSScriptRoot
$ComposeFile = "docker-compose.yml"
$ServiceName = "cashew-wizard" # Used for service filtering in logs
$null = $ServiceName # Silence linter: variable is used in switch
$ContainerName = "cashew-import-wizard"
$Port = 5000

function Write-Header($msg) {
    Write-Host "`n🥜  $msg" -ForegroundColor Cyan
    Write-Host ("─" * 50) -ForegroundColor DarkGray
}

function Wait-ForHealthy {
    Write-Host "   Waiting for container to become healthy..." -NoNewline
    for ($i = 0; $i -lt 15; $i++) {
        Start-Sleep 1
        $status = docker inspect --format='{{.State.Status}}' $ContainerName 2>$null
        if ($status -eq "running") {
            $code = try { (Invoke-WebRequest "http://localhost:$Port" -UseBasicParsing -TimeoutSec 2).StatusCode } catch { 0 }
            if ($code -eq 200) { Write-Host " ✓" -ForegroundColor Green; return $true }
        }
        Write-Host "." -NoNewline
    }
    Write-Host " (timed out)" -ForegroundColor Yellow
    return $false
}

switch ($Command) {

    "start" {
        Write-Header "Starting Cashew Import Wizard"
        docker compose -f $ComposeFile up --build -d
        if ($LASTEXITCODE -eq 0) {
            if (Wait-ForHealthy) {
                Write-Host "`n   ✅ App is running at http://localhost:$Port" -ForegroundColor Green
                Start-Process "http://localhost:$Port"
            } else {
                Write-Host "`n   ⚠ Container started but health check timed out. Check logs:" -ForegroundColor Yellow
                Write-Host "      .\manage.ps1 logs" -ForegroundColor DarkGray
            }
        }
    }

    "stop" {
        Write-Header "Stopping Cashew Import Wizard"
        docker compose -f $ComposeFile stop
        Write-Host "   ✅ Stopped." -ForegroundColor Green
    }

    "restart" {
        Write-Header "Restarting (no rebuild)"
        docker compose -f $ComposeFile restart
        if (Wait-ForHealthy) {
            Write-Host "`n   ✅ App is running at http://localhost:$Port" -ForegroundColor Green
        }
    }

    "rebuild" {
        Write-Header "Rebuilding and restarting"
        Write-Host "   Stopping existing container..." -ForegroundColor DarkGray
        docker compose -f $ComposeFile down
        Write-Host "   Building fresh image (no cache)..." -ForegroundColor DarkGray
        docker compose -f $ComposeFile build --no-cache
        docker compose -f $ComposeFile up -d
        if ($LASTEXITCODE -eq 0) {
            if (Wait-ForHealthy) {
                Write-Host "`n   ✅ Rebuilt and running at http://localhost:$Port" -ForegroundColor Green
                Start-Process "http://localhost:$Port"
            }
        }
    }

    "logs" {
        $svcFilter = switch ($Arg) {
            'wizard' { $ServiceName }
            'ollama' { 'ollama' }
            default  { '' }
        }
        $label = if ($svcFilter) { "Streaming logs — $svcFilter (Ctrl+C to stop)" } else { "Streaming logs — all services (Ctrl+C to stop)" }
        Write-Header $label
        if ($svcFilter) {
            docker compose -f $ComposeFile logs -f --tail=100 $svcFilter
        } else {
            docker compose -f $ComposeFile logs -f --tail=50
        }
    }

    "status" {
        Write-Header "Container Status"
        $info = docker inspect $ContainerName 2>$null | ConvertFrom-Json
        if (-not $info) {
            Write-Host "   ❌ Container '$ContainerName' does not exist." -ForegroundColor Red
            Write-Host "      Run: .\manage.ps1 start" -ForegroundColor DarkGray
        } else {
            $state   = $info[0].State.Status
            $started = $info[0].State.StartedAt
            $image   = $info[0].Config.Image
            $emoji   = if ($state -eq "running") { "✅" } else { "🔴" }
            Write-Host "   $emoji Status  : $state" -ForegroundColor $(if ($state -eq "running") { "Green" } else { "Red" })
            Write-Host "   📦 Image   : $image" -ForegroundColor White
            Write-Host "   🕐 Started : $started" -ForegroundColor White
            Write-Host "   🌐 URL     : http://localhost:$Port" -ForegroundColor White

            if ($state -eq "running") {
                $code = try { (Invoke-WebRequest "http://localhost:$Port" -UseBasicParsing -TimeoutSec 3).StatusCode } catch { "unreachable" }
                Write-Host "   🔌 HTTP    : $code" -ForegroundColor $(if ($code -eq 200) { "Green" } else { "Yellow" })
            }
        }
        Write-Host ""
        docker compose -f $ComposeFile ps
    }

    "shell" {
        Write-Header "Opening shell inside container"
        $status = docker inspect --format='{{.State.Status}}' $ContainerName 2>$null
        if ($status -ne "running") {
            Write-Host "   ❌ Container is not running. Start it first: .\manage.ps1 start" -ForegroundColor Red
        } else {
            Write-Host "   Type 'exit' to leave the container shell.`n" -ForegroundColor DarkGray
            docker exec -it $ContainerName /bin/bash
        }
    }

    "clean" {
        Write-Header "Full cleanup"
        Write-Host "   This will remove the container, network, and built image." -ForegroundColor Yellow
        $confirm = Read-Host "   Are you sure? (y/N)"
        if ($confirm -match "^[Yy]$") {
            docker compose -f $ComposeFile down --rmi local --volumes --remove-orphans
            Write-Host "   ✅ All resources removed." -ForegroundColor Green
        } else {
            Write-Host "   Cancelled." -ForegroundColor DarkGray
        }
    }

    "deploy" {
        Write-Header "Deploy to remote Docker host (Proxmox)"
        Write-Host @"
   To deploy to your Proxmox server, run these commands on the SERVER:

   1. Copy files to the server:
      scp -r . user@<proxmox-ip>:/opt/cashew-wizard

   2. SSH into the server:
      ssh user@<proxmox-ip>

   3. Build and start on the server:
      cd /opt/cashew-wizard
      docker compose up --build -d

   4. (Optional) Set a different port — edit docker-compose.yml:
      ports:
        - "8080:5000"   # access on port 8080

   5. Access the app:
      http://<proxmox-ip>:5000

   Alternatively, use Docker context to deploy directly from this machine:
      docker context create proxmox --docker "host=ssh://user@<proxmox-ip>"
      docker context use proxmox
      docker compose up --build -d
      docker context use default    # switch back to local
"@ -ForegroundColor White
    }

    "pull-model" {
        $model = if ($env:OLLAMA_MODEL) { $env:OLLAMA_MODEL } else { 'llama3.2:3b' }
        Write-Header "Pulling Ollama model: $model"
        Write-Host "   Making sure ollama container is running..." -ForegroundColor DarkGray
        docker compose -f $ComposeFile up -d ollama | Out-Null
        Start-Sleep 2
        Write-Host "   Pulling model (this may take several minutes on first run)..." -ForegroundColor DarkGray
        docker exec cashew-ollama ollama pull $model
        if ($LASTEXITCODE -eq 0) {
            Write-Host "`n   ✅ Model '$model' is ready." -ForegroundColor Green
        } else {
            Write-Host "`n   ❌ Pull failed — is the ollama container running?" -ForegroundColor Red
            Write-Host "      Try: .\manage.ps1 logs ollama" -ForegroundColor DarkGray
        }
    }

    "open" {
        Write-Host "`n   Opening http://localhost:$Port ..." -ForegroundColor Cyan
        Start-Process "http://localhost:$Port"
    }

    "help" {
        Write-Host @"

🥜  Cashew Import Wizard — Management Script
$("─" * 50)

USAGE:  .\manage.ps1 <command>

COMMANDS:
  start      Build image (if needed) and start the container
             Opens browser automatically when ready
  
  stop       Gracefully stop the running container
  
  restart    Restart container without rebuilding the image
             Use after config-only changes (e.g. docker-compose.yml)
  
  rebuild    Full no-cache rebuild + restart
             Use after ANY code changes (*.py, *.html)
  
  logs       Stream live logs from the container (Ctrl+C to exit)
  
  status     Show container health, image info, and HTTP reachability
  
  shell      Open an interactive bash shell inside the container
             Useful for debugging or inspecting the filesystem
  
  clean      Stop container and remove image, network, and volumes
             Use to fully reset before a fresh start
  
  deploy     Print instructions for deploying to your Proxmox server

  pull-model Pull the Ollama LLM model (llama3.2:3b by default)
             Set env var OLLAMA_MODEL to override the model name
             Only needed once — persisted in the ollama_data volume

  open       Open the wizard in the default browser

EXAMPLES:
  .\manage.ps1 start            # first run or after being stopped
  .\manage.ps1 rebuild          # after editing Python or HTML files
  .\manage.ps1 logs             # watch all logs live
  .\manage.ps1 logs wizard      # wizard container logs only
  .\manage.ps1 logs ollama      # ollama container logs only
  .\manage.ps1 pull-model       # download llama3.2:3b (first time setup)
  .\manage.ps1 shell            # debug inside the wizard container
  .\manage.ps1 clean            # full reset

APP URL:    http://localhost:$Port
"@ -ForegroundColor Cyan
    }
}
