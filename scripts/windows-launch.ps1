# Windows PowerShell 5.1, x64. Keep downloaded tools and Python in this checkout.
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $root
$runtime = Join-Path $root '.runtime\windows'
$null = [IO.Directory]::CreateDirectory($runtime)
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

function Get-PortableTool($name, $url, $digest, $entry, $patterns) {
    $destination = Join-Path $runtime $name
    $executable = Join-Path $destination $entry
    if (Test-Path -LiteralPath $executable -PathType Leaf) { return $executable }

    Write-Host "正在下载并校验 $name，首次启动可能需要几分钟。"
    $work = Join-Path $runtime ([Guid]::NewGuid().ToString())
    $null = [IO.Directory]::CreateDirectory($work)
    try {
        $zip = Join-Path $work 'download.zip'
        $client = New-Object Net.WebClient
        try { $client.DownloadFile($url, $zip) } finally { $client.Dispose() }
        if ((Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash -ne $digest) {
            throw "$name 下载校验失败，请重新启动。"
        }
        $unpacked = Join-Path $work 'files'
        $null = [IO.Directory]::CreateDirectory($unpacked)
        & tar.exe -xf $zip -C $unpacked @patterns
        if ($LASTEXITCODE -ne 0 -or !(Test-Path -LiteralPath (Join-Path $unpacked $entry))) {
            throw "$name 解压失败。"
        }
        [IO.Directory]::Move($unpacked, $destination)
    } finally { Remove-Item -LiteralPath $work -Force -Recurse }
    return $executable
}

try {
    $arch = $env:PROCESSOR_ARCHITECTURE
    if ($env:PROCESSOR_ARCHITEW6432) { $arch = $env:PROCESSOR_ARCHITEW6432 }
    if ($arch -ne 'AMD64') { throw '此启动器适用于 x64 Windows 10/11。' }
    $lockPath = Join-Path $runtime 'launcher.lock'
    try { $lock = [IO.File]::Open($lockPath, 'OpenOrCreate', 'ReadWrite', 'None') }
    catch [IO.IOException] {
        if (Test-Path -LiteralPath (Join-Path $runtime 'ready')) {
            Start-Process 'http://127.0.0.1:3000'
        } else { Write-Host '已有启动窗口正在准备服务。' }
        exit 0
    }
    $ready = Join-Path $runtime 'ready'
    if (Test-Path -LiteralPath $ready) { Remove-Item -LiteralPath $ready }
    $uv = Get-PortableTool 'uv-0.13.10' 'https://github.com/astral-sh/uv/releases/download/0.13.10/uv-x86_64-pc-windows-msvc.zip' '297b3881fe1adfb922becc2c1613202abb41dc83ea5ff43d472aa087ca1f8683' 'uv.exe' @('uv.exe')
    $node = Get-PortableTool 'node-24.23.0' 'https://nodejs.org/dist/v24.23.0/node-v24.23.0-win-x64.zip' '7f8cb5585b380e593928948c25f94dedea987f5f5a8d51fbbf3b2a1511cc8772' 'node-v24.23.0-win-x64\node.exe' @()
    $env:PATH = (Split-Path $node) + ';' + $env:PATH
    $env:UV_CACHE_DIR = Join-Path $runtime 'uv-cache'
    $env:UV_PYTHON_INSTALL_DIR = Join-Path $runtime 'python'
    $env:UV_PROJECT_ENVIRONMENT = Join-Path $root '.venv'
    $env:PYTHONUTF8 = '1'
    $env:PYTHONPATH = Join-Path $root 'backend'
    $env:NEXT_TELEMETRY_DISABLED = '1'
    Write-Host '正在准备独立 Python 3.12 环境。'
    & $uv sync --frozen --no-dev --python 3.12 --managed-python
    if ($LASTEXITCODE -ne 0) { throw 'Python 依赖安装失败。' }
    $python = Join-Path $root '.venv\Scripts\python.exe'
    & $python -c "from dotenv import load_dotenv; import os,sys; load_dotenv('.env'); sys.exit(0 if os.getenv('DATABASE_URL') else 10)"
    if ($LASTEXITCODE -eq 10) {
        $pg = Get-PortableTool 'postgres-18.7-2' 'https://get.enterprisedb.com/postgresql/postgresql-18.7-2-windows-x64-binaries.zip' '74f3740a2e7844118857f297c2067d226f8f2b0652de96022ce54bb27cd60a79' 'pgsql\bin\pg_ctl.exe' @('pgsql/bin', 'pgsql/lib', 'pgsql/share')
        $env:WORKSPACE_PG_BIN = Split-Path $pg
    } elseif ($LASTEXITCODE -ne 0) { throw '无法读取数据库配置。' }
    & $python -u (Join-Path $PSScriptRoot 'windows_workspace.py')
    exit $LASTEXITCODE
} catch {
    Write-Host ("启动失败：" + $_.Exception.Message) -ForegroundColor Red
    exit 1
} finally {
    if ($lock) {
        if (Test-Path -LiteralPath $ready) { Remove-Item -LiteralPath $ready }
        $lock.Dispose()
    }
}
