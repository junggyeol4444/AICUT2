AICUT Windows 앱
빌드: 2026-12-14, 브랜치 aicut-source-2026-12-01 커밋 5c64617 (GitHub Windows 빌드 실행 번호 49294737805)

[실행 방법]
1. 이 exe 폴더를 통째로 PC에 둡니다. 폴더 안의 파일을 따로 빼내지 마세요.
2. START_AICUT.bat 을 더블클릭합니다.
   - 처음 한 번은 AICUT.exe 조각 6개(AICUT.exe.001 ~ AICUT.exe.006)를 합쳐 AICUT.exe를 만든 뒤 실행합니다.
   - 그다음부터는 AICUT.exe를 바로 실행해도 됩니다.
3. 시작 메뉴에 설치하려면 2번으로 AICUT.exe가 만들어진 뒤 install.cmd 를 실행합니다.
   (install.cmd는 이 폴더에 AICUT.exe가 있어야 설치합니다. 사용 설명은 사용방법.md)

[AICUT.exe를 조각으로 올린 이유]
GitHub는 100MB가 넘는 파일을 저장소에 올릴 수 없습니다. 246MB인 AICUT.exe만 45MB씩 6조각으로 나눴고, 나머지 파일은 빌드 그대로입니다.

[확인한 것]
- 합친 AICUT.exe: 246,070,272바이트, SHA-256 48d49dc6874bf09c53431c38bb70225bc9ab9d827c947e22054bbe76aaea6dfc
  (직접 확인: PowerShell에서 Get-FileHash .\AICUT.exe)
- GitHub Windows 빌드에서 앱 런타임(resources/aicut-runtime.exe) 상태 확인 ok, Windows에서 화면 검사(JS) 154개 통과

[아직 안 한 것]
- 서명하지 않은 실행 파일입니다. Windows가 실행 전에 경고를 띄우면 '추가 정보 → 실행'을 눌러야 할 수 있습니다.
- 사용자 PC에서는 아직 실행해 보지 않았습니다.
