#Requires -Version 7.0
<#
.SYNOPSIS
    ZsxqCrawler 一键发版：改版本号 → 门禁 → 提交 → 打包 → 打 tag → 发 GitHub Release。

.DESCRIPTION
    把 docs/打包指导.md §8 那份手工清单固化成一条命令，顺序固定、每步失败即停：

      1. 前置校验：工作区干净、在 main、新版本号大于当前
      2. 同步四处版本号：package.json、backend/version.py、CHANGELOG.md、docs 与 README 的「适用版本」
      3. 跑 static_check --only version，不通过就回滚退出
      4. 提交 chore(release): x.y.z，推 origin 与 github
      5. 打包：当前不是管理员时自动提权跑 scripts\build-offline.bat
      6. 校验产物体积（防止出成 230 KB 空壳）
      7. 生成 docs-archive-v<版本>-<日期>.zip
      8. 打 annotated tag v<版本>，推双远端
      9. 创建 GitHub Release 并上传 Setup / portable / blockmap / 文档归档

.PARAMETER Version
    目标版本号，形如 1.2.0。必须大于 package.json 里的当前版本。

.PARAMETER Notes
    Release 说明的 Markdown 文件。缺省从 CHANGELOG 里该版本段生成。

.PARAMETER DryRun
    只打印将要做什么，不写文件、不提交、不打包、不上传。

.PARAMETER SkipBuild
    跳过打包，直接用 dist 里已有的产物（适合打包已完成、只想补 tag 与 Release）。

.PARAMETER SkipTag
    只改版本号并提交，不打 tag、不发 Release。

.PARAMETER SkipDocsArchive
    不生成文档归档包。

.EXAMPLE
    pwsh -NoProfile -File scripts\release.ps1 -Version 1.2.0

.EXAMPLE
    pwsh -NoProfile -File scripts\release.ps1 -Version 1.2.0 -DryRun
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$Version,
    [string]$Notes,
    [switch]$DryRun,
    [switch]$SkipBuild,
    [switch]$SkipTag,
    [switch]$SkipDocsArchive
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$Date = Get-Date -Format "yyyy-MM-dd"
$Owner = "iamyouyb00"
$Repo = "ZsxqCrawler"

function Write-Step([string]$Text) { Write-Host "`n=== $Text ===" -ForegroundColor Cyan }
function Write-Ok([string]$Text) { Write-Host "  [OK] $Text" -ForegroundColor Green }
function Write-Warn([string]$Text) { Write-Host "  [!!] $Text" -ForegroundColor Yellow }
function Write-Fail([string]$Text) { Write-Host "  [XX] $Text" -ForegroundColor Red }

function Assert-Clean {
    $dirty = & git status --porcelain
    if ($dirty) {
        Write-Fail "工作区不干净，先把改动提交或暂存："
        $dirty | ForEach-Object { "       $_" }
        throw "工作区不干净"
    }
}

# ---------- 1. 前置校验 ----------
Write-Step "1/9 前置校验"

$pkgPath = Join-Path $root "package.json"
$verPath = Join-Path $root "backend\version.py"
$changePath = Join-Path $root "CHANGELOG.md"

$current = (Get-Content -LiteralPath $pkgPath -Raw | ConvertFrom-Json).version
if ($Version -notmatch '^\d+\.\d+\.\d+$') { throw "版本号必须是 x.y.z 形式，收到：$Version" }
if ([version]$Version -le [version]$current) { throw "新版本 $Version 必须大于当前 $current" }
Write-Ok "当前 $current → 目标 $Version（$Date）"

$branch = (& git rev-parse --abbrev-ref HEAD).Trim()
if ($branch -ne "main") { throw "当前分支是 $branch，发版要求 main" }
Write-Ok "分支 main"

if (-not $DryRun) { Assert-Clean; Write-Ok "工作区干净" }

$changelog = Get-Content -LiteralPath $changePath -Raw
$changelog = $changelog -replace "`r`n", "`n"
if ($changelog -notmatch '## \[未发布\]') { throw "CHANGELOG 里没有 [未发布] 段" }
$unreleasedBody = ($changelog -split '## \[未发布\]')[1]
if ($unreleasedBody -match '^\s*（暂无）' -or $unreleasedBody.Trim().Length -lt 5) {
    throw "CHANGELOG 的 [未发布] 段是空的，先写清楚这次改了什么再发版"
}
Write-Ok "CHANGELOG [未发布] 段有内容"

# ---------- 2. 同步版本号 ----------
Write-Step "2/9 同步四处版本号"

if ($DryRun) {
    Write-Warn "[DryRun] 将修改 package.json / backend/version.py / CHANGELOG.md / docs+README 的「适用版本」行"
}
else {
    (Get-Content -LiteralPath $pkgPath -Raw) -replace '"version"\s*:\s*"[^"]+"', "`"version`": `"$Version`"" |
        Set-Content -LiteralPath $pkgPath -NoNewline -Encoding utf8
    Write-Ok "package.json"

    (Get-Content -LiteralPath $verPath -Raw) -replace '__version__\s*=\s*"[^"]+"', "__version__ = `"$Version`"" |
        Set-Content -LiteralPath $verPath -NoNewline -Encoding utf8
    Write-Ok "backend/version.py"

    # [未发布] 定版为 [新版本] - 日期，顶部留一个空的 [未发布]
    $start = $changelog.IndexOf('## [未发布]')
    $end = $changelog.IndexOf("`n---`n", $start)
    if ($end -lt 0) { throw "CHANGELOG 的 [未发布] 段后面没有 --- 分隔线，结构不对" }
    $block = $changelog.Substring($start, $end - $start).TrimEnd()
    $block = $block -replace '## \[未发布\]', "## [$Version] - $Date"
    $newChangelog = $changelog.Substring(0, $start) +
        "## [未发布]`n`n（暂无）`n`n---`n`n" + $block + "`n`n---`n" +
        $changelog.Substring($end + 5)
    Set-Content -LiteralPath $changePath -Value $newChangelog -NoNewline -Encoding utf8
    Write-Ok "CHANGELOG.md 定版 $Version"

    # 只改「适用版本」行，历史叙述里的旧版本号保持原样
    $docFiles = @(Join-Path $root "README.md") + @(Get-ChildItem (Join-Path $root "docs") -Filter "*.md" | ForEach-Object { $_.FullName })
    $touched = 0
    foreach ($file in $docFiles) {
        $text = Get-Content -LiteralPath $file -Raw
        if (-not $text) { continue }
        $lines = $text -split "`n"
        $hit = $false
        for ($i = 0; $i -lt $lines.Count; $i++) {
            if ($lines[$i] -match '适用版本' -and $lines[$i] -match 'v\d+\.\d+\.\d+') {
                $lines[$i] = $lines[$i] -replace 'v\d+\.\d+\.\d+', "v$Version"
                $hit = $true
            }
        }
        if ($hit) {
            Set-Content -LiteralPath $file -Value ($lines -join "`n") -NoNewline -Encoding utf8
            $touched++
        }
    }
    Write-Ok "文档「适用版本」更新 $touched 处"
}

# ---------- 3. 门禁 ----------
Write-Step "3/9 版本一致性门禁"
if ($DryRun) {
    Write-Warn "[DryRun] 将跑 static_check --only version"
}
else {
    $env:PYTHONIOENCODING = "utf-8"
    $out = & ".\.venv\Scripts\python.exe" -B "scripts\static_check.py" --only version 2>&1
    $out | ForEach-Object { "       $_" }
    if ($LASTEXITCODE -ne 0) {
        & git checkout -- package.json backend/version.py CHANGELOG.md docs README.md
        throw "版本一致性检查未通过，已回滚版本号改动"
    }
    Write-Ok "版本一致性通过"
}

if ($SkipTag -and $DryRun) {
    Write-Warn "[DryRun] 到此为止（-SkipTag）"
    return
}

# ---------- 4. 提交 ----------
Write-Step "4/9 提交版本号"
if ($DryRun) {
    Write-Warn "[DryRun] 将提交 chore(release): $Version"
}
else {
    & git add -A
    $msg = @"
chore(release): $Version

- package.json / backend/version.py / CHANGELOG.md / docs 与 README 的「适用版本」
  同步到 v$Version（历史叙述里的旧版本号保持原样）
- CHANGELOG 的 [未发布] 定版为 [$Version] - $Date，顶部留空的 [未发布]
"@
    $msgFile = Join-Path $root ".tmp_release_msg.txt"
    Set-Content -LiteralPath $msgFile -Value $msg -Encoding utf8
    & git commit -F $msgFile | Select-Object -Last 2
    Remove-Item -LiteralPath $msgFile -Force
    for ($i = 1; $i -le 4; $i++) {
        & git push origin HEAD 2>&1 | Select-Object -Last 1
        if ($LASTEXITCODE -eq 0) { Write-Ok "已推 origin"; break }
        Start-Sleep -Seconds (4 * $i)
    }
    for ($i = 1; $i -le 6; $i++) {
        & git -c http.version=HTTP/1.1 push github HEAD 2>&1 | Select-Object -Last 1
        if ($LASTEXITCODE -eq 0) { Write-Ok "已推 github"; break }
        Start-Sleep -Seconds (5 * $i)
    }
}

# ---------- 5. 打包 ----------
Write-Step "5/9 打包"
$setup = Join-Path $root "dist\ZsxqCrawler-Setup-$Version.exe"
if ($SkipBuild) {
    Write-Warn "按 -SkipBuild 跳过，使用已有产物"
}
elseif ($DryRun) {
    Write-Warn "[DryRun] 将提权运行 scripts\build-offline.bat（约 8–12 分钟）"
}
else {
    $isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
        [Security.Principal.WindowsBuiltInRole]::Administrator)
    # 出包前清场：残留的应用或后端会锁住 dist\win-unpacked
    $stale = Get-Process -Name "zsxq-backend", "知识星球数据采集器" -ErrorAction SilentlyContinue
    if ($stale) {
        Write-Warn "检测到应用/后端在运行，先退出：$($stale.Id -join ', ')"
        $stale | ForEach-Object { Stop-Process -Id $_.Id -Force -ErrorAction SilentlyContinue }
        Start-Sleep -Seconds 3
    }

    $buildLog = Join-Path $root ".tmp_build.log"
    Remove-Item -LiteralPath $buildLog -Force -ErrorAction SilentlyContinue
    if ($isAdmin) {
        & cmd.exe /c "scripts\build-offline.bat > `"$buildLog`" 2>&1"
    }
    else {
        Write-Warn "当前不是管理员，自动提权（会弹 UAC）"
        $inner = "cd /d `"$root`" && scripts\build-offline.bat > `"$buildLog`" 2>&1"
        Start-Process -FilePath "cmd.exe" -ArgumentList "/c", $inner -Verb RunAs -Wait
    }
    if (-not (Test-Path -LiteralPath $setup)) { throw "打包没生成 $setup，日志见 .tmp_build.log" }
    Write-Ok "打包完成"
}

# ---------- 6. 校验产物 ----------
Write-Step "6/9 校验产物"
if ($DryRun) {
    Write-Warn "[DryRun] 将校验 Setup 体积 > 100 MB、blockmap 存在"
}
elseif ($SkipBuild) {
    if (-not (Test-Path -LiteralPath $setup)) { throw "按 -SkipBuild 跳过打包，但 $setup 不存在" }
    $mb = [math]::Round((Get-Item -LiteralPath $setup).Length / 1MB, 1)
    Write-Ok "Setup $mb MB"
}
else {
    $mb = [math]::Round((Get-Item -LiteralPath $setup).Length / 1MB, 1)
    if ($mb -lt 100) {
        throw "Setup 只有 $mb MB，像是空壳（非管理员终端打包的典型症状），查 .tmp_build.log"
    }
    if (-not (Test-Path -LiteralPath "$setup.blockmap")) { Write-Warn "缺 blockmap，增量更新会不可用" }
    Write-Ok "Setup $mb MB，体积正常"
}

# ---------- 7. 文档归档 ----------
Write-Step "7/9 文档归档"
$archive = Join-Path $root "dist\docs-archive-v$Version-$($Date -replace '-','').zip"
if ($SkipDocsArchive) {
    Write-Warn "按 -SkipDocsArchive 跳过"
}
elseif ($DryRun) {
    Write-Warn "[DryRun] 将生成 $([System.IO.Path]::GetFileName($archive))"
}
else {
    $stage = Join-Path $root ".tmp_docs_archive"
    $inner2 = Join-Path $stage "docs-archive-v$Version"
    if (Test-Path -LiteralPath $stage) { Remove-Item -LiteralPath $stage -Recurse -Force }
    New-Item -ItemType Directory -Path (Join-Path $inner2 "docs") -Force | Out-Null
    New-Item -ItemType Directory -Path (Join-Path $inner2 ".github\ISSUE_TEMPLATE") -Force | Out-Null
    foreach ($f in @("README.md", "CONTRIBUTING.md", "AGENTS.md", "CHANGELOG.md", "SECURITY.md", "LICENSE")) {
        Copy-Item -LiteralPath (Join-Path $root $f) -Destination $inner2
    }
    Copy-Item -LiteralPath (Join-Path $root ".github\pull_request_template.md") -Destination (Join-Path $inner2 ".github")
    foreach ($f in @("bug_report.md", "config.yml")) {
        $p = Join-Path $root ".github\ISSUE_TEMPLATE\$f"
        if (Test-Path -LiteralPath $p) { Copy-Item -LiteralPath $p -Destination (Join-Path $inner2 ".github\ISSUE_TEMPLATE") }
    }
    $docItems = Get-ChildItem (Join-Path $root "docs") -File
    foreach ($f in $docItems) { Copy-Item -LiteralPath $f.FullName -Destination (Join-Path $inner2 "docs") }

    $head = (& git rev-parse --short HEAD).Trim()
    $readmeText = @"
ZsxqCrawler 文档归档包
=======================

版本：v$Version
归档日期：$Date
提交：$head

内容
----
根目录文档：README.md  CONTRIBUTING.md  AGENTS.md  CHANGELOG.md  SECURITY.md  LICENSE
docs/：$($docItems.Count) 份文档（含数据字典、文档总索引 README.md）
.github/：pull_request_template.md 与 ISSUE_TEMPLATE/（缺陷报告表单、私密安全通告入口）

阅读顺序
--------
1. README.md                 项目是什么、怎么启动
2. docs/README.md            文档总索引（按角色找文档、职责边界、改动→同步矩阵）
3. docs/软件大纲.md           架构与业务口径
4. docs/开发指南.md           改代码前读
5. docs/数据字典.md           表结构与字段约束
6. docs/测试手册.md           怎么测、怎么写用例
7. docs/维护手册.md           数据目录、参数、排障、备份
8. docs/打包指导.md           出安装包
9. SECURITY.md               安全边界与漏洞上报
10. docs/商业与合规.md + docs/COMMERCIAL_LICENSE.md + docs/THIRD_PARTY_NOTICES.md   法务

说明
----
- 本包是纯文档快照，不含源码、依赖与运行数据。
- 文档正文以仓库当前提交为准；此包用于对外分发与留档。
- 本包由 scripts/release.ps1 生成。
"@
    Set-Content -LiteralPath (Join-Path $inner2 "归档说明.txt") -Value $readmeText -Encoding utf8BOM

    Add-Type -AssemblyName System.IO.Compression.FileSystem
    if (Test-Path -LiteralPath $archive) { Remove-Item -LiteralPath $archive -Force }
    [System.IO.Compression.ZipFile]::CreateFromDirectory($inner2, $archive,
        [System.IO.Compression.CompressionLevel]::Optimal, $true)
    Remove-Item -LiteralPath $stage -Recurse -Force
    Write-Ok "$([System.IO.Path]::GetFileName($archive))  $([math]::Round((Get-Item $archive).Length / 1KB, 0)) KB"
}

# ---------- 8. 打 tag ----------
Write-Step "8/9 打 tag"
if ($SkipTag) {
    Write-Warn "按 -SkipTag 跳过 tag 与 Release"
    Write-Step "完成"
    return
}
if ($DryRun) {
    Write-Warn "[DryRun] 将创建 annotated tag v$Version 并推双远端"
}
else {
    if (& git tag --list "v$Version") { throw "tag v$Version 已存在" }
    $tagMsg = Join-Path $root ".tmp_tag_msg.txt"
    Set-Content -LiteralPath $tagMsg -Value "ZsxqCrawler $Version`n`n发布产物见 GitHub Release v$Version。" -Encoding utf8
    & git tag -a "v$Version" -F $tagMsg HEAD
    Remove-Item -LiteralPath $tagMsg -Force
    for ($i = 1; $i -le 4; $i++) {
        & git push origin "v$Version" 2>&1 | Select-Object -Last 1
        if ($LASTEXITCODE -eq 0) { Write-Ok "tag 已推 origin"; break }
        Start-Sleep -Seconds (4 * $i)
    }
    for ($i = 1; $i -le 6; $i++) {
        & git -c http.version=HTTP/1.1 push github "v$Version" 2>&1 | Select-Object -Last 1
        if ($LASTEXITCODE -eq 0) { Write-Ok "tag 已推 github"; break }
        Start-Sleep -Seconds (5 * $i)
    }
}

# ---------- 9. GitHub Release ----------
Write-Step "9/9 GitHub Release"
if ($DryRun) {
    Write-Warn "[DryRun] 将创建 Release 并上传 Setup / portable / blockmap / 文档归档"
    Write-Step "DryRun 结束"
    return
}

$cred = "protocol=https`nhost=github.com`n`n" | git credential fill 2>$null
$token = (($cred -split "`n") | Where-Object { $_ -like 'password=*' }) -replace '^password=',''
if (-not $token) { throw "git 凭据里没有 github.com 的令牌，先在命令行 push 一次完成登录" }
$headers = @{ Authorization = "Bearer $token"; "User-Agent" = "ZsxqCrawler-release"; Accept = "application/vnd.github+json" }

$assets = @()
$assets += $setup
$assets += "$setup.blockmap"
$portable = Join-Path $root "dist\ZsxqCrawler-$Version-portable.exe"
if (Test-Path -LiteralPath $portable) { $assets += $portable }
if (Test-Path -LiteralPath $archive) { $assets += $archive }
$assets = $assets | Where-Object { Test-Path -LiteralPath $_ }

# Release 说明：优先用 -Notes 指定的文件，否则从 CHANGELOG 抽该版本段
if ($Notes) {
    if (-not (Test-Path -LiteralPath $Notes)) { throw "找不到说明文件：$Notes" }
    $body = Get-Content -LiteralPath $Notes -Raw
}
else {
    $cl = (Get-Content -LiteralPath $changePath -Raw) -replace "`r`n", "`n"
    $marker = "## [$Version] - "
    $at = $cl.IndexOf($marker)
    if ($at -lt 0) {
        $body = "见 CHANGELOG.md 的 [$Version] 段。"
        Write-Warn "CHANGELOG 里找不到 [$Version] 段，Release 说明用占位文字"
    }
    else {
        $nextAt = $cl.IndexOf("`n---`n", $at)
        $body = if ($nextAt -gt 0) { $cl.Substring($at, $nextAt - $at).Trim() } else { $cl.Substring($at).Trim() }
        $body = $body + "`n`n## 下载`n`n| 文件 | 用途 |`n|---|---|`n" +
            "| ``ZsxqCrawler-Setup-$Version.exe`` | 安装版，装到 ``C:\Program Files``，需管理员 |`n" +
            "| ``ZsxqCrawler-$Version-portable.exe`` | 免安装单文件，数据在 exe 同级 |`n" +
            "| ``ZsxqCrawler-Setup-$Version.exe.blockmap`` | 增量更新用 |`n" +
            "| ``docs-archive-v$Version-*.zip`` | 文档快照，纯 Markdown |"
    }
}

$payload = @{ tag_name = "v$Version"; name = "ZsxqCrawler $Version"; body = $body; draft = $false; prerelease = $false } |
    ConvertTo-Json -Depth 3
$release = Invoke-RestMethod -Method Post `
    -Uri "https://api.github.com/repos/$Owner/$Repo/releases" `
    -Headers $headers -Body ([System.Text.Encoding]::UTF8.GetBytes($payload)) `
    -ContentType "application/json; charset=utf-8" -TimeoutSec 120
Write-Ok "Release 已创建 id=$($release.id)"

foreach ($file in $assets) {
    $name = Split-Path -Path $file -Leaf
    $mb = [math]::Round((Get-Item -LiteralPath $file).Length / 1MB, 2)
    $uri = "https://uploads.github.com/repos/$Owner/$Repo/releases/$($release.id)/assets?name=" + [uri]::EscapeDataString($name)
    $sw = [System.Diagnostics.Stopwatch]::StartNew()
    $resp = Invoke-RestMethod -Method Post -Uri $uri -Headers $headers -InFile $file `
        -ContentType "application/octet-stream" -TimeoutSec 270
    $sw.Stop()
    Write-Ok "$name  $mb MB  state=$($resp.state)  $([math]::Round($sw.Elapsed.TotalSeconds,1))s"
}

Write-Step "完成"
Write-Host "  Release: $($release.html_url)" -ForegroundColor Green
Write-Host "  tag    : v$Version" -ForegroundColor Green