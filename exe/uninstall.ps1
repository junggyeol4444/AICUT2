# AICUT Studio 제거 - install.ps1로 설치한 앱 폴더, 바로 가기, 앱 목록 등록을 지웁니다.
# 사용자 데이터(프로젝트 DB·설정·로그)는 기본으로 남기며, 물어본 뒤 사용자가 고르면 지웁니다.
param([switch]$FromTemp, [switch]$Quiet, [switch]$RemoveUserData)
$ErrorActionPreference = 'Stop'
$Target = Join-Path $env:LOCALAPPDATA 'Programs\AICUT'
$UninstallKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\AICUT'
$Executable = Join-Path $Target 'AICUT.exe'

if (-not $FromTemp) {
  # 앱 폴더 안에서 실행 중이면 그 폴더를 지울 수 없으므로 임시 폴더의 복사본으로 다시 실행합니다.
  $copy = Join-Path $env:TEMP ('aicut-uninstall-' + [guid]::NewGuid().ToString('N') + '.ps1')
  Copy-Item -LiteralPath $PSCommandPath -Destination $copy
  Set-Location -LiteralPath $env:TEMP
  $arguments = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', $copy, '-FromTemp')
  if ($Quiet) { $arguments += '-Quiet' }
  if ($RemoveUserData) { $arguments += '-RemoveUserData' }
  & powershell.exe @arguments
  exit $LASTEXITCODE
}

Add-Type -AssemblyName System.Windows.Forms
function Ask([string]$Text) {
  if ($Quiet) { return $false }
  $answer = [System.Windows.Forms.MessageBox]::Show($Text, 'AICUT 제거', 'YesNo', 'Question', 'Button2')
  return $answer -eq [System.Windows.Forms.DialogResult]::Yes
}
function Tell([string]$Text) { if (-not $Quiet) { [void][System.Windows.Forms.MessageBox]::Show($Text, 'AICUT 제거') } }

try {
  if (@(Get-Process -Name 'AICUT', 'aicut-runtime' -ErrorAction SilentlyContinue).Count -gt 0) {
    Tell 'AICUT가 실행 중입니다. 앱을 닫은 뒤 다시 제거하세요.'
    exit 1
  }
  if (-not $Quiet -and -not (Ask "AICUT 앱을 제거할까요?`n앱 폴더: $Target")) { exit 0 }

  $shell = New-Object -ComObject WScript.Shell
  $list = Join-Path $Target 'installed-shortcuts.txt'
  if (Test-Path -LiteralPath $list) {
    foreach ($path in Get-Content -LiteralPath $list -Encoding UTF8) {
      # 이 앱을 가리키는 바로 가기만 지웁니다.
      if ($path -and $path.EndsWith('.lnk') -and (Test-Path -LiteralPath $path) -and
          $shell.CreateShortcut($path).TargetPath -ieq $Executable) { Remove-Item -LiteralPath $path -Force }
    }
  }
  # 설치 위치에 AICUT.exe가 있을 때만 앱 폴더를 지웁니다.
  if (Test-Path -LiteralPath $Executable) { Remove-Item -LiteralPath $Target -Recurse -Force }
  if (Test-Path -LiteralPath $UninstallKey) { Remove-Item -LiteralPath $UninstallKey -Recurse -Force }

  # Electron 사용자 데이터 폴더 중 AICUT DB(aicut.db)가 실제로 있는 곳만 후보로 봅니다.
  $data = @(@((Join-Path $env:APPDATA 'aicut-studio'), (Join-Path $env:APPDATA 'AICUT')) |
            Where-Object { Test-Path -LiteralPath (Join-Path $_ 'aicut.db') })
  if ($data.Count -gt 0) {
    $question = "사용자 데이터도 지울까요? (기본: 남김)`n`n" + ($data -join "`n") +
      "`n`n프로젝트 DB·설정·로그·백업, 그리고 이 폴더 안 outputs에 저장된 영상이 지워집니다." +
      "`n직접 고른 저장 폴더의 영상과 모델 폴더는 지우지 않습니다."
    if ($RemoveUserData -or (Ask $question)) {
      foreach ($folder in $data) { Remove-Item -LiteralPath $folder -Recurse -Force }
    }
  }
  Tell 'AICUT를 제거했습니다.'
} finally {
  Remove-Item -LiteralPath $PSCommandPath -Force -ErrorAction SilentlyContinue
}
