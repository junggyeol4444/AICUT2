// Copies the per-user installer next to AICUT.exe in a packaged folder.
const { readFileSync, writeFileSync, copyFileSync } = require('node:fs');
const path = require('node:path');

function stageInstaller(output, version) {
  if (!/^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$/.test(String(version))) throw new Error(`앱 버전 형식이 올바르지 않습니다: ${version}`);
  const install = readFileSync(path.join(__dirname, 'install.ps1'), 'utf8');
  if (!install.includes("'__AICUT_VERSION__'")) throw new Error('install.ps1에 버전 자리표시가 없습니다.');
  // The BOM (﻿) is kept: Windows PowerShell 5.1 needs it to read the Korean messages.
  writeFileSync(path.join(output, 'install.ps1'), install.replace("'__AICUT_VERSION__'", `'${version}'`), 'utf8');
  for (const name of ['uninstall.ps1', 'install.cmd']) copyFileSync(path.join(__dirname, name), path.join(output, name));
  return ['install.cmd', 'install.ps1', 'uninstall.ps1'].map(name => path.join(output, name));
}

module.exports = { stageInstaller };
