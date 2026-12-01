import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { mkdtempSync, readFileSync, rmSync, existsSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';

const require = createRequire(import.meta.url);
const { stageInstaller } = require('../scripts/windows-installer/stage.cjs');
const folder = path.resolve('scripts/windows-installer');
const read = name => readFileSync(path.join(folder, name));

test('PowerShell scripts carry a UTF-8 BOM and avoid PowerShell 7-only syntax', () => {
  for (const name of ['install.ps1', 'uninstall.ps1']) {
    const bytes = read(name);
    assert.deepEqual([...bytes.subarray(0, 3)], [0xef, 0xbb, 0xbf], name);
    const code = bytes.toString('utf8').split('\n').filter(line => !line.trim().startsWith('#')).join('\n');
    assert.doesNotMatch(code, /\?\?|\?\.|\s\?\s[^:]+\s:\s/, name);
  }
  assert.match(read('install.cmd').toString('ascii'), /-ExecutionPolicy Bypass -File "%~dp0install\.ps1"/);
});

test('uninstall only touches the app folder, its own shortcuts and asks before user data', () => {
  const script = read('uninstall.ps1').toString('utf8');
  assert.match(script, /\$Target = Join-Path \$env:LOCALAPPDATA 'Programs\\AICUT'/);
  assert.match(script, /if \(Test-Path -LiteralPath \$Executable\) \{ Remove-Item -LiteralPath \$Target -Recurse -Force \}/);
  assert.match(script, /TargetPath -ieq \$Executable/);
  assert.match(script, /'YesNo', 'Question', 'Button2'/);
  assert.match(script, /Join-Path \$_ 'aicut\.db'/);
  assert.match(script, /\$RemoveUserData -or \(Ask \$question\)/);
});

test('staging writes the version into the installer next to AICUT.exe', () => {
  const output = mkdtempSync(path.join(tmpdir(), 'aicut-installer-'));
  try {
    const files = stageInstaller(output, '1.2.3');
    assert.deepEqual(files.map(file => path.basename(file)), ['install.cmd', 'install.ps1', 'uninstall.ps1']);
    const install = readFileSync(path.join(output, 'install.ps1'));
    assert.deepEqual([...install.subarray(0, 3)], [0xef, 0xbb, 0xbf]);
    assert.match(install.toString('utf8'), /\$Version = '1\.2\.3'/);
    assert.doesNotMatch(install.toString('utf8'), /__AICUT_VERSION__/);
    assert.ok(existsSync(path.join(output, 'uninstall.ps1')));
    assert.throws(() => stageInstaller(output, "1.0.0'; rm -r"), /버전 형식/);
  } finally { rmSync(output, {recursive:true, force:true}); }
});
