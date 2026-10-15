# Восстановление удалённых репозиториев и отправка кода.
#
# ПОЧЕМУ СКРИПТ, А НЕ СТРОКИ В ТЕРМИНАЛЕ. Длинные команды, скопированные
# в консоль, склеиваются в одну строку и превращаются в мусор: именно так
# и получился набор из четырёх адресов отправки у одного репозитория.
# Скрипт выполняет шаги по очереди и печатает, что получилось.
#
# ПОЧЕМУ HTTPS, А НЕ SSH. Ключей SSH на машине нет, поэтому адреса вида
# `git@github.com:...` работать не могут — они и давали «Permission denied
# (publickey)». HTTPS с сохранёнными учётными данными работает.
#
# Запуск (из корня репозитория):
#     powershell -ExecutionPolicy Bypass -File scripts\setup_remotes.ps1
#     powershell -ExecutionPolicy Bypass -File scripts\setup_remotes.ps1 -Push
#
# Сообщения нарочно латиницей: русский текст в выводе PowerShell 5.1
# отображается кракозябрами, если файл не в той кодировке, а понять,
# что произошло, надо с первого раза.

param(
    [string]$GitHub = "https://github.com/VKmoto/Invora.git",
    [string]$Amvera = "https://git.mia0.amvera.ru/vkmoto/invora",
    [string]$Branch = "main",
    [switch]$Push,
    [switch]$SkipAmvera
)

$ErrorActionPreference = "Stop"

Write-Output ""
Write-Output "=== [1/5] Clean up old remotes ==="
foreach ($name in @("origin", "amvera")) {
    $existing = git remote 2>$null
    if ($existing -contains $name) {
        git remote remove $name | Out-Null
        Write-Output "  removed: $name"
    } else {
        Write-Output "  not present: $name"
    }
}

Write-Output ""
Write-Output "=== [2/5] origin -> GitHub (HTTPS only) ==="
git remote add origin $GitHub | Out-Null
git remote set-url origin $GitHub | Out-Null
Write-Output "  origin = $GitHub"

if (-not $SkipAmvera) {
    Write-Output ""
    Write-Output "=== [3/5] amvera -> Amvera repo (HTTPS only) ==="
    Write-Output "  amvera = $Amvera"
    Write-Output "  (check this address on the Repository tab of your Amvera app)"
    git remote add amvera $Amvera | Out-Null
} else {
    Write-Output ""
    Write-Output "=== [3/5] Amvera skipped ==="
}

Write-Output ""
Write-Output "=== [4/5] Resulting configuration ==="
git remote -v

Write-Output ""
Write-Output "=== [5/5] Commits waiting to be sent ==="
git log --oneline -3

if (-not $Push) {
    Write-Output ""
    Write-Output "DRY RUN: nothing was pushed."
    Write-Output "Run the same command with -Push to send the code."
    exit 0
}

Write-Output ""
Write-Output "=== Pushing to GitHub ==="
git push -u origin $Branch
if ($LASTEXITCODE -ne 0) {
    Write-Output "FAILED: GitHub refused the push. See the message above."
    exit 1
}

if (-not $SkipAmvera) {
    Write-Output ""
    Write-Output "=== Pushing to Amvera (login and password of your Amvera account) ==="
    git push amvera "${Branch}:${Branch}"
    if ($LASTEXITCODE -ne 0) {
        Write-Output "GitHub is done. Amvera refused:"
        Write-Output "  - check the address on the Repository tab"
        Write-Output "  - if the app builds the 'master' branch, push like this:"
        Write-Output "      git push amvera ${Branch}:master"
    }
}

Write-Output ""
Write-Output "Done. Next: wait for the build on Amvera and check /version."
