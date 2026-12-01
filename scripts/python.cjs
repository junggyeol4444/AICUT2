const { spawnSync } = require('node:child_process');
const executable = process.env.AICUT_PYTHON || (process.platform === 'win32' ? 'python' : 'python3');
const result = spawnSync(executable, ['-X', 'utf8', ...process.argv.slice(2)], {
  stdio: 'inherit', windowsHide: true, env: { ...process.env, PYTHONUTF8: '1' },
});
if (result.error) console.error(`Python 실행 실패: ${result.error.message}. AICUT_PYTHON을 설정하세요.`);
process.exit(result.status ?? 1);
