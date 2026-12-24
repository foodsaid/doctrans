# doctrans 一键安装（原生 Windows，MinerU 解析用 DirectML 上显卡）。在 PowerShell 里执行：
#   powershell -ExecutionPolicy Bypass -File install.ps1 [-Yes]
#
# 做的事（每一步都能重复执行）：
#   1. 检查 uv，没有时用 winget 安装（先问）；没有 Pango 时用 winget 装 MSYS2 再装 Pango（先问），并把 WEASYPRINT_DLL_DIRECTORIES 写进用户环境变量
#   2. 从 GitHub Release 下载 doctrans 安装包和锁定清单，按 SHA256SUMS 校验；装了 gh 并已登录时再校验来源证明
#      （证明这些文件由本仓库的发布流程构建），装进独立环境（依赖按哈希安装，--require-hashes），把 dt、doctrans 放到 %USERPROFILE%\.local\bin
#   3. 安装已验证版本的 MinerU，它的依赖按 Release 里的锁定清单 requirements-mineru.txt 定版本、按哈希装；下载它的模型（约 2 GB，先问）
#
# 环境变量 DOCTRANS_REQUIRE_ATTESTATION=1：没法校验来源证明时停下，不跳过。
#   4. 本机配置：把 MinerU 锁成本地模式、关遥测，建工作区，检查环境（dt setup，不联网）
#
# 只连 GitHub Release、PyPI（uv 装依赖）、MSYS2 镜像和 MinerU 的模型下载地址。不需要管理员权限。
param([switch]$Yes)
$ErrorActionPreference = "Stop"

$Version = if ($env:DOCTRANS_VERSION) { $env:DOCTRANS_VERSION } else { "1.1.2" }
$MineruVersion = "4.5.0"
$Repo = "foodsaid/doctrans"
$Release = "https://github.com/$Repo/releases/download/v$Version"
$Prefix = if ($env:DOCTRANS_PREFIX) { $env:DOCTRANS_PREFIX } else { Join-Path $env:LOCALAPPDATA "doctrans" }
$Bin = if ($env:DOCTRANS_BIN) { $env:DOCTRANS_BIN } else { Join-Path $env:USERPROFILE ".local\bin" }
$PangoDir = "C:\msys64\mingw64\bin"
$env:PYTHONUTF8 = "1"

function Say($text) { Write-Host "`n==> $text" }
function Fail($text) { Write-Host "`n✗ $text" -ForegroundColor Red; exit 1 }
function Ask($question) {
    if ($Yes) { return $true }
    return (Read-Host "$question [y/N]") -match '^[yY]$'
}

Say "1/4 检查工具"
if (-not (Get-Command uv -ErrorAction SilentlyContinue) -and (Get-Command winget -ErrorAction SilentlyContinue) `
        -and (Ask "需要 uv（管理 Python 和依赖），现在用 winget 安装？")) {
    winget install --id astral-sh.uv -e --accept-package-agreements --accept-source-agreements
    # winget 改的是注册表里的 PATH，当前窗口看不到：重新读一遍
    $env:PATH = (@($env:PATH) + @("User", "Machine" | ForEach-Object { [Environment]::GetEnvironmentVariable("PATH", $_) })) -join ";"
}
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Fail "需要 uv（管理 Python 和依赖）：winget install --id astral-sh.uv -e，装好后开一个新的 PowerShell 重新执行本脚本"
}
if (Test-Path (Join-Path $PangoDir "libpango-1.0-0.dll")) {
    Write-Host "Pango 已安装 ✓"
} elseif (Ask "排版需要 Pango：现在用 winget 安装 MSYS2，再用它安装 Pango？") {
    if (-not (Test-Path "C:\msys64\usr\bin\bash.exe")) { winget install --id MSYS2.MSYS2 -e --accept-package-agreements --accept-source-agreements }
    & C:\msys64\usr\bin\bash.exe -lc "pacman -Sy --noconfirm --needed mingw-w64-x86_64-pango"
    if ($LASTEXITCODE -ne 0) { Fail "Pango 没装上：见手册 3.7（MSYS2 镜像慢时换近的镜像）" }
} else {
    Fail "没装 Pango：见手册 3.7，装好后重新执行本脚本"
}
[Environment]::SetEnvironmentVariable("WEASYPRINT_DLL_DIRECTORIES", $PangoDir, "User")
$env:WEASYPRINT_DLL_DIRECTORIES = $PangoDir

Say "2/4 安装 doctrans $Version"
$Tmp = Join-Path ([IO.Path]::GetTempPath()) ("doctrans-" + [Guid]::NewGuid())
New-Item -ItemType Directory -Path $Tmp | Out-Null
try {
    $Wheel = "doctrans-$Version-py3-none-any.whl"
    foreach ($f in @($Wheel, "requirements.txt", "SHA256SUMS")) {
        Invoke-WebRequest -UseBasicParsing -Uri "$Release/$f" -OutFile (Join-Path $Tmp $f)
    }
    $Files = @($Wheel, "requirements.txt")
    try {  # MinerU 的锁定清单从 0.13.0 起随 Release 发布；更早的版本没有，MinerU 按原来的方式安装
        Invoke-WebRequest -UseBasicParsing -Uri "$Release/requirements-mineru.txt" -OutFile (Join-Path $Tmp "requirements-mineru.txt")
        $Files += "requirements-mineru.txt"
    } catch { }
    $sums = @{}
    foreach ($line in Get-Content (Join-Path $Tmp "SHA256SUMS")) {
        $hash, $name = $line -split '\s+', 2
        $sums[$name.Trim()] = $hash.ToLower()
    }
    foreach ($f in $Files) {
        $actual = (Get-FileHash -Algorithm SHA256 (Join-Path $Tmp $f)).Hash.ToLower()
        if ($sums[$f] -ne $actual) { Fail "校验失败：$f 和 Release 里的 SHA256SUMS 对不上，已停止" }
        Write-Host "${f}: OK"
    }
    # 来源证明：SHA256SUMS 和安装包来自同一个 Release，只防传输出错；来源证明由 GitHub 签发，Release 被替换也能发现
    $GhReady = $false
    if (Get-Command gh -ErrorAction SilentlyContinue) {
        gh auth status *> $null
        $GhReady = ($LASTEXITCODE -eq 0)
    }
    if ($GhReady) {
        foreach ($f in $Files) {
            gh attestation verify (Join-Path $Tmp $f) --repo $Repo --signer-workflow "$Repo/.github/workflows/release.yml" *> $null
            if ($LASTEXITCODE -ne 0) { Fail "来源证明校验失败：$f 不是本仓库的发布流程构建的，已停止" }
        }
        Write-Host "来源证明 ✓（$($Files -join ', ') 由 $Repo 的发布流程构建）"
    } elseif ($env:DOCTRANS_REQUIRE_ATTESTATION -eq "1") {
        Fail "要求校验来源证明（DOCTRANS_REQUIRE_ATTESTATION=1），但没装 gh 或没登录（gh auth login）"
    } else {
        Write-Host "跳过来源证明校验（没装 GitHub CLI 或没登录）。想校验：装 gh、gh auth login 后重新执行本脚本"
    }
    $MineruLock = $null
    if ($Files -contains "requirements-mineru.txt") {  # 第 3 步还要用：临时目录在这一步结束时删掉
        $MineruLock = Join-Path $Prefix "requirements-mineru.txt"
    }
    $Venv = Join-Path $Prefix "venv"
    if (Test-Path $Venv) { Remove-Item -Recurse -Force $Venv }
    New-Item -ItemType Directory -Force -Path $Prefix, $Bin | Out-Null
    uv venv --quiet --python 3.12 $Venv
    $Py = Join-Path $Venv "Scripts\python.exe"
    uv pip install --quiet --python $Py --require-hashes -r (Join-Path $Tmp "requirements.txt")
    uv pip install --quiet --python $Py --no-deps (Join-Path $Tmp $Wheel)
    if ($LASTEXITCODE -ne 0) { Fail "doctrans 没装上" }
    if ($MineruLock) { Copy-Item (Join-Path $Tmp "requirements-mineru.txt") $MineruLock -Force }
} finally {
    Remove-Item -Recurse -Force $Tmp -ErrorAction SilentlyContinue
}
foreach ($cmd in @("dt", "doctrans")) {  # 小启动脚本：设好编码和 Pango 路径再调用环境里的命令
    Set-Content -Encoding ASCII -Path (Join-Path $Bin "$cmd.cmd") -Value @(
        "@echo off",
        "set PYTHONUTF8=1",
        "set WEASYPRINT_DLL_DIRECTORIES=$PangoDir",
        "`"$Venv\Scripts\$cmd.exe`" %*"
    )
}
Write-Host "doctrans $Version → $Bin\dt.cmd ✓"

# 锁定清单跟着 doctrans 的版本走：装别的版本（DOCTRANS_VERSION）或脚本比 Release 新时，MinerU 以清单里的版本为准
if ($MineruLock) {
    $Locked = Select-String -Path $MineruLock -Pattern '^mineru==([0-9.]+)' | Select-Object -First 1
    if ($Locked) { $MineruVersion = $Locked.Matches[0].Groups[1].Value }
}
Say "3/4 MinerU $MineruVersion（本地解析，DirectML 用显卡）"
$current = ""
if (Get-Command mineru -ErrorAction SilentlyContinue) {
    $current = ((mineru --version 2>$null) -join " " | Select-String -Pattern '\d+\.\d+\.\d+').Matches.Value
}
if ($current -eq $MineruVersion) {
    Write-Host "MinerU $current 已安装 ✓"
} else {
    if ($MineruLock) {
        # uv tool 不校验约束文件里的哈希：先按锁定清单定好每个依赖的版本装上，再按哈希重装一遍（对不上就停），
        # 并删掉清单里没有的包（如旧版本带进来的 gradio、orjson，见 docs/dependencies.md）
        uv tool install --quiet --force --python 3.12 -c $MineruLock "mineru==$MineruVersion"
        if ($LASTEXITCODE -ne 0) { Fail "MinerU 没装上" }
        $ToolPy = Join-Path (uv tool dir) "mineru\Scripts\python.exe"
        uv pip sync --quiet --python $ToolPy --require-hashes --reinstall $MineruLock
        if ($LASTEXITCODE -ne 0) { Fail "MinerU 的依赖和锁定清单的哈希对不上，已停止" }
    } else {
        uv tool install --quiet --force --python 3.12 "mineru==$MineruVersion"
    }
    uv tool update-shell | Out-Null
}
$ToolBin = (uv tool dir --bin)
$env:PATH = "$Bin;$ToolBin;$env:PATH"
# 升级 MinerU 后可能要换一套模型：看当前版本要用的齐不齐，不看目录是不是空的
# （经过 cmd 执行：Windows PowerShell 5.1 会把命令写到 stderr 的内容当成错误，直接中止脚本）
cmd /c "mineru-kit models verify --tier standard >nul 2>nul"
if ($LASTEXITCODE -eq 0) {
    Write-Host "MinerU 的模型已下载 ✓"
} elseif (Ask "下载 MinerU 的模型（全新约 2 GB，升级只补缺的）？不下载的话第一次解析时自动下载") {
    mineru-kit models download --tier standard
}

Say "4/4 本机配置和环境检查"
if ((& "$Bin\dt.cmd" --help 2>$null) -join " " -match "[{,]setup[,}]") {
    & "$Bin\dt.cmd" setup
} else {  # 0.8.0 还没有 dt setup：直接做它的 MinerU 那两步
    $MineruHome = Join-Path $env:USERPROFILE ".mineru"
    New-Item -ItemType Directory -Force -Path $MineruHome | Out-Null
    Push-Location $MineruHome; mineru server start 2>$null | Out-Null; Pop-Location
    mineru config set parse_server.local.mode managed
    mineru telemetry disable
    & "$Bin\doctrans.cmd" doctor
}

$userPath = [Environment]::GetEnvironmentVariable("PATH", "User")
if (-not (($userPath -split ';') -contains $Bin)) {
    Write-Host "`n提示：$Bin 不在 PATH 里。执行下面这行后开一个新的 PowerShell："
    Write-Host "  [Environment]::SetEnvironmentVariable('PATH', `"$Bin;`" + [Environment]::GetEnvironmentVariable('PATH','User'), 'User')"
}
$DataHome = if ($env:DOCTRANS_HOME) { $env:DOCTRANS_HOME } else { Join-Path $env:USERPROFILE "doctrans-data" }
Write-Host "`n完成。把书放进 $DataHome\inbox，然后执行：dt `"书名.pdf`""
