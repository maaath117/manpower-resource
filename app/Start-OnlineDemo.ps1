$ErrorActionPreference = 'Stop' # 通过公网健康检查后才打印分享地址。
$appDir = $PSScriptRoot
$data = Join-Path $appDir 'data/online'
$ssh = (Get-Command ssh.exe).Source
$stdout = Join-Path $data 'ssh-tunnel.stdout.log'
$stderr = Join-Path $data 'ssh-tunnel.stderr.log'
$pidPath = Join-Path $data 'ssh-tunnel.pid'
$credentials = Join-Path $appDir 'data/private/online-demo-access.json'
$hostKeySha256 = 'A46EAAAC1C6E6D87D66B565A76EFD5D0D5208C40E205DB3FEDEDB1CED7BF40D3'

function Find-VerifiedUrl() {
    # 无入参。从本进程日志取最新域名，只在公网响应匹配演练实例时返回。
    $log = [string](Get-Content -LiteralPath $stdout -Raw -ErrorAction SilentlyContinue) +
           [string](Get-Content -LiteralPath $stderr -Raw -ErrorAction SilentlyContinue)
    $candidates = [regex]::Matches($log, 'https://[a-z0-9-]+[.]app[.]lhr[.]life')
    if (!$candidates.Count) { return }
    $url = $candidates[$candidates.Count - 1].Value
    $json = curl.exe --noproxy '*' --silent --fail --max-time 8 "$url/api/v1/health" 2>$null
    if ($LASTEXITCODE -ne 0) { return }
    try {
        $health = $json | ConvertFrom-Json
        if ($health.ok -and $health.data.publicDemo -and $health.data.status -eq 'ready') { return $url }
    }
    catch { return }
}

if (!(Test-Path -LiteralPath $credentials)) { throw '请先使用线上配置引导独立演练账号。' }
& (Join-Path $appDir 'Start-Pilot.ps1') -Config (Join-Path $appDir 'config.online.yaml') | Out-Null
$process = $null
if (Test-Path -LiteralPath $pidPath) {
    $process = Get-Process -Id ([int](Get-Content -LiteralPath $pidPath)) -ErrorAction SilentlyContinue
    if ($process -and $process.Path -ne $ssh) { $process = $null }
}

if (!$process) {
    # 用官方发布的 ED25519 指纹核验主机密钥，避免把演练凭据发到冒名服务。
    $keys = @(ssh-keyscan.exe -T 7 -t ed25519 localhost.run 2>$null | Where-Object {
        $_ -match '^localhost[.]run ssh-ed25519 [A-Za-z0-9+/=]+$'
    } | Where-Object {
        $wire = [Convert]::FromBase64String(($_ -split ' ')[2])
        [Convert]::ToHexString([System.Security.Cryptography.SHA256]::HashData($wire)) -eq $hostKeySha256
    })
    if (!$keys.Count) { throw 'SSH 主机公钥未通过校验。' }
    $known = Join-Path $data 'localhost-run.known_hosts'
    $keys | Select-Object -Unique | Set-Content -Encoding ascii -LiteralPath $known
    $flags = @(
        '-F', 'NUL', '-T', '-o', 'StrictHostKeyChecking=yes', '-o', ('UserKnownHostsFile="' + $known + '"'),
        '-o', 'GlobalKnownHostsFile=NUL', '-o', 'IdentityFile=none', '-o', 'IdentityAgent=none',
        '-o', 'IdentitiesOnly=yes', '-o', 'BatchMode=yes', '-o', 'ExitOnForwardFailure=yes',
        '-o', 'ServerAliveInterval=15', '-o', 'ServerAliveCountMax=3', '-o', 'HostKeyAlgorithms=ssh-ed25519',
        '-R', '80:127.0.0.1:8766', 'nokey@localhost.run', '--', '--inject-http-proxy-headers'
    )
    $launch = @{
        FilePath = $ssh
        ArgumentList = $flags
        WorkingDirectory = $data
        WindowStyle = 'Hidden'
        PassThru = $true
        RedirectStandardOutput = $stdout
        RedirectStandardError = $stderr
    }
    $process = Start-Process @launch
    $process.Id | Set-Content -LiteralPath $pidPath
}

for ($attempt = 0; $attempt -lt 8; $attempt++) {
    if ($process.HasExited) { throw "隧道进程已退出。日志 $stderr" }
    $url = Find-VerifiedUrl
    if ($url) {
        $url | Set-Content -LiteralPath (Join-Path $data 'public-url.txt')
        Write-Output $url
        return
    }
    Start-Sleep -Seconds 1
}
throw "公网地址未通过演练健康检查。日志 $stderr"
