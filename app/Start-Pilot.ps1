param([switch]$RuleOnly, [string]$Config) # 默认启动本机实例，可显式选择另一个配置。

$ErrorActionPreference = 'Stop' # 启动失败必须可见。
$appDir = $PSScriptRoot
$runtime = Join-Path $appDir 'data/runtime'
$python = Join-Path $appDir '.venv/Scripts/python.exe'
if (!(Test-Path -LiteralPath $python)) { throw '项目虚拟环境不存在，请先安装 requirements.txt。' }

function Read-LocalStatus($Uri) {
    # 入参为本机 URL，返回健康数据；端口未启动时返回空，启动方随后核验。
    try { return Invoke-RestMethod -Uri $Uri -NoProxy -TimeoutSec 3 }
    catch { return $null }
}

function Start-HiddenService($Executable, $Arguments, $Folder, $LogDirectory, $Name) {
    # 入参为进程和日志位置，返回后台进程，启动失败时向上报告。
    $launch = @{
        FilePath = $Executable
        ArgumentList = $Arguments
        WorkingDirectory = $Folder
        WindowStyle = 'Hidden'
        PassThru = $true
        RedirectStandardOutput = Join-Path $LogDirectory "$Name.stdout.log"
        RedirectStandardError = Join-Path $LogDirectory "$Name.stderr.log"
    }
    $process = Start-Process @launch
    $process.Id | Set-Content -LiteralPath (Join-Path $LogDirectory "$Name.pid")
    return $process
}

function Wait-LocalStatus($Process, $Uri, $Log) {
    # 入参为已启动进程、探针及日志名，成功时返回健康数据，否则终止启动。
    for ($attempt = 0; $attempt -lt 12; $attempt++) {
        if ($Process.HasExited) { throw "服务启动失败，请查看 $Log。" }
        $status = Read-LocalStatus $Uri
        if ($status) { return $status }
        Start-Sleep -Seconds 1
    }
    throw "服务未通过启动检查，请查看 $Log。"
}

Push-Location $appDir
$previousConfig = $env:ONBOARDING_CONFIG
try {
    if ($Config) {
        $env:ONBOARDING_CONFIG = (Resolve-Path -LiteralPath $Config).Path
    }
    $env:PYTHONUTF8 = '1'
    $settingsJson = & $python -c "import json; from onboarding.settings import load_settings; c=load_settings(); print(json.dumps({'server':c['server'],'ollama':c['ollama'],'data':str(c['storage']['database'].parent)}))"
    if ($LASTEXITCODE -ne 0) { throw '无法读取项目配置。' }
    $settings = $settingsJson | ConvertFrom-Json
    $data = $settings.data
    New-Item -ItemType Directory -Force $data | Out-Null
    $bindHost = $settings.server.host
    if ($bindHost.Contains(':')) { $bindHost = "[$bindHost]" }
    $appUrl = 'http://{0}:{1}' -f $bindHost, $settings.server.port
    $ollamaUrl = $settings.ollama.url
    if (!$RuleOnly -and !(Read-LocalStatus "$ollamaUrl/api/version")) {
        $ollama = Join-Path $runtime 'ollama.exe'
        if (!(Test-Path -LiteralPath $ollama)) { throw '本机 Ollama 未启动，且项目目录下不存在便携运行包。' }
        $env:OLLAMA_HOST = ([Uri]$ollamaUrl).Authority
        $env:OLLAMA_NO_CLOUD = '1'
        $env:OLLAMA_MODELS = Join-Path $runtime 'models'
        $env:OLLAMA_KEEP_ALIVE = '10m'
        $env:OLLAMA_NUM_PARALLEL = '1'
        $env:OLLAMA_MAX_LOADED_MODELS = '1'
        $ollamaProcess = Start-HiddenService $ollama 'serve' $runtime $runtime 'ollama'
        Wait-LocalStatus $ollamaProcess "$ollamaUrl/api/version" 'data/runtime/ollama.stderr.log' | Out-Null
    }
    $healthUrl = "$appUrl/api/v1/health"
    $health = Read-LocalStatus $healthUrl
    if (!$health) {
        $apiProcess = Start-HiddenService $python '-m onboarding.cli serve' $appDir $data 'api'
        $health = Wait-LocalStatus $apiProcess $healthUrl (Join-Path $data 'api.stderr.log')
    }
    if (!$health.ok -or $health.data.status -ne 'ready') { throw '工作台未通过健康检查。' }
    Write-Output "$appUrl/  ($($health.data.mode))"
}
finally {
    $env:ONBOARDING_CONFIG = $previousConfig
    Pop-Location
}
