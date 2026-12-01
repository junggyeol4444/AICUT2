# AICUT Studio 설치 - 현재 사용자 계정에만 설치하며 관리자 권한이 필요 없습니다.
# 사용: 이 폴더의 install.cmd 실행 (또는 powershell -ExecutionPolicy Bypass -File install.ps1 [-DesktopShortcut] [-Quiet])
param([switch]$DesktopShortcut, [switch]$Quiet)
$ErrorActionPreference = 'Stop'
$Version = '__AICUT_VERSION__'
$Source = (Resolve-Path -LiteralPath $PSScriptRoot).Path.TrimEnd('\')
$Target = Join-Path $env:LOCALAPPDATA 'Programs\AICUT'
$UninstallKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\AICUT'
$Executable = Join-Path $Target 'AICUT.exe'

function Say([string]$Text) { if (-not $Quiet) { Write-Host $Text } }

if (-not (Test-Path -LiteralPath (Join-Path $Source 'AICUT.exe'))) { throw "이 폴더에 AICUT.exe가 없습니다: $Source" }
if ($Source -ieq $Target.TrimEnd('\')) { throw '설치된 폴더에서는 설치할 수 없습니다. 내려받은 배포 폴더의 install.cmd를 실행하세요.' }
$running = @(Get-Process -Name 'AICUT', 'aicut-runtime' -ErrorAction SilentlyContinue)
if ($running.Count -gt 0) { throw 'AICUT가 실행 중입니다. 앱을 닫은 뒤 다시 설치하세요.' }

Say "AICUT $Version 을(를) 설치합니다: $Target"
Say '프로젝트 DB·설정·로그(사용자 데이터 폴더)와 따로 고른 저장 폴더·모델 폴더는 건드리지 않습니다.'
New-Item -ItemType Directory -Force -Path $Target | Out-Null
# 앱 폴더만 배포 폴더와 같게 맞춥니다(이전 버전의 남은 파일 정리). 설치 스크립트 자체는 복사하지 않습니다.
& robocopy.exe $Source $Target /MIR /XF install.ps1 install.cmd /R:2 /W:1 /NFL /NDL /NJH /NJS /NP | Out-Null
if ($LASTEXITCODE -ge 8) { throw "파일 복사에 실패했습니다 (robocopy 종료 코드 $LASTEXITCODE)." }
if (-not (Test-Path -LiteralPath $Executable)) { throw '복사 후 AICUT.exe를 찾지 못했습니다.' }

if (-not $DesktopShortcut -and -not $Quiet) {
  $answer = Read-Host '바탕 화면에도 바로 가기를 만들까요? (Y/N)'
  $DesktopShortcut = [bool]($answer.Trim() -match '^(y|yes|ㅛ|예|네)')
}
$shell = New-Object -ComObject WScript.Shell
$shortcuts = @(Join-Path ([Environment]::GetFolderPath('Programs')) 'AICUT.lnk')
if ($DesktopShortcut) { $shortcuts += Join-Path ([Environment]::GetFolderPath('Desktop')) 'AICUT.lnk' }
foreach ($path in $shortcuts) {
  $link = $shell.CreateShortcut($path)
  $link.TargetPath = $Executable
  $link.WorkingDirectory = $Target
  $link.IconLocation = "$Executable,0"
  $link.Save()
}
# 제거할 때 이 목록의 바로 가기만 지웁니다.
Set-Content -LiteralPath (Join-Path $Target 'installed-shortcuts.txt') -Value $shortcuts -Encoding UTF8

$sizeKb = [int]((Get-ChildItem -LiteralPath $Target -Recurse -File | Measure-Object -Property Length -Sum).Sum / 1KB)
New-Item -Path $UninstallKey -Force | Out-Null
$uninstall = 'powershell.exe -NoProfile -ExecutionPolicy Bypass -File "' + (Join-Path $Target 'uninstall.ps1') + '"'
$values = @{ DisplayName = 'AICUT Studio'; DisplayVersion = $Version; Publisher = 'AICUT'; InstallLocation = $Target;
             DisplayIcon = $Executable; UninstallString = $uninstall }
foreach ($name in $values.Keys) { New-ItemProperty -Path $UninstallKey -Name $name -Value $values[$name] -PropertyType String -Force | Out-Null }
foreach ($name in 'NoModify', 'NoRepair') { New-ItemProperty -Path $UninstallKey -Name $name -Value 1 -PropertyType DWord -Force | Out-Null }
New-ItemProperty -Path $UninstallKey -Name 'EstimatedSize' -Value $sizeKb -PropertyType DWord -Force | Out-Null

Say '설치를 마쳤습니다. 시작 메뉴의 AICUT로 실행하세요. 제거는 Windows 설정 > 앱 > 설치된 앱의 AICUT Studio에서 합니다.'
