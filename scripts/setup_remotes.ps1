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
    Write-Output "Amvera builds the 'master' branch of its repository, so the code"
    Write-Output "is pushed as ${Branch}:master. Pushing '${Branch}' alone would"
    Write-Output "leave the built branch empty and the build would not start."
    git push amvera "${Branch}:master"
    if ($LASTEXITCODE -ne 0) {
        Write-Output ""
        Write-Output "Amvera refused. Check, in this order:"
        Write-Output "  1. The address on the Repository tab of the app."
        Write-Output "  2. Login and password of your Amvera account."
        Write-Output "     If no password is asked for and the error appears at once,"
        Write-Output "     the credential helper is silent. Ask git directly:"
        Write-Output "       git -c credential.helper= push amvera ${Branch}:master"
        Write-Output "  3. Two-factor auth on the account: Amvera names it as a cause"
        Write-Output "     of console authentication errors."
    }
}

Write-Output ""
Write-Output "Done. Next: wait for the build on Amvera and check /version."
Write-Output ""
Write-Output "To confirm what was built, compare the fingerprints:"
Write-Output "  python scripts\code_fingerprint.py        (this machine)"
Write-Output "  curl https://<your-domain>/version        (the server)"
Write-Output "If they differ, the server is running other code."
