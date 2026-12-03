const { spawnSync } = require('node:child_process');
const { mkdirSync, writeFileSync, copyFileSync, cpSync } = require('node:fs');
const path = require('node:path');

async function main() {
  if (process.platform !== 'win32') throw new Error('Windows 패키지는 Windows에서 빌드하세요.');
  const python = process.env.AICUT_PYTHON || 'python';
  const tools = path.resolve('.build/python-tools');
  const env = { ...process.env, PYTHONUTF8: '1', PYTHONPATH: [tools, process.env.PYTHONPATH].filter(Boolean).join(path.delimiter) };
  const build = spawnSync(python, ['-X', 'utf8', '-m', 'PyInstaller', '--noconfirm', '--clean', '--onefile',
    '--name', 'aicut-runtime', '--distpath', '.build/sidecar', '--workpath', '.build/pyinstaller',
    '--specpath', '.build', '--paths', path.resolve('.'), '--add-data', `${path.resolve('backend/schema.sql')}:backend`, '--add-data', `${path.resolve('backend/model_worker.py')}:backend`,
    '--add-data', `${path.resolve('dist')}:dist`, '--add-data', `${path.resolve('backend/local_ai.py')}:backend`, '--add-data', `${path.resolve('backend/model_identity.py')}:backend`, '--add-data', `${path.resolve('backend/longform_transport.py')}:backend`, '--add-data', `${path.resolve('backend/longform_topic_hierarchy.py')}:backend`, '--add-data', `${path.resolve('backend/longform_topic_detail.py')}:backend`, '--add-data', `${path.resolve('backend/longform_topic_planning.py')}:backend`, '--add-data', `${path.resolve('backend/style_worker.py')}:backend`,
    '--add-data', `${path.resolve('backend/broadcast_audio_worker.py')}:backend`, '--add-data', `${path.resolve('backend/speaker_worker.py')}:backend`, '--add-data', `${path.resolve('backend/framing_worker.py')}:backend`, '--add-data', `${path.resolve('backend/visual_alignment.py')}:backend`, '--add-data', `${path.resolve('backend/motion_worker.py')}:backend`, '--add-data', `${path.resolve('backend/motion_analysis.py')}:backend`,
    '--add-data', `${path.resolve('backend/motion_timing.py')}:backend`, '--add-data', `${path.resolve('backend/timeline_clock.py')}:backend`,
    '--add-data', `${path.resolve('backend/reference_worker.py')}:backend`,
    // Script-mode dependencies of the worker files above.
    '--add-data', `${path.resolve('backend/reference_signals.py')}:backend`,
    '--add-data', `${path.resolve('backend/visual_effects.py')}:backend`,
    '--add-data', `${path.resolve('backend/alignment_benchmark.py')}:backend`,
    '--add-data', `${path.resolve('backend/sound_grounding.py')}:backend`,
    '--add-data', `${path.resolve('backend/mixed_sound_grounding.py')}:backend`,
    '--add-data', `${path.resolve('backend/content_types.py')}:backend`,
    '--add-data', `${path.resolve('backend/pause_tightening.py')}:backend`,
    '--add-data', `${path.resolve('backend/reference_style.py')}:backend`,
    '--add-data', `${path.resolve('backend/reference_style_worker.py')}:backend`,
    '--add-data', `${path.resolve('backend/font_identification.py')}:backend`,
    '--add-data', `${path.resolve('backend/speech_audio.py')}:backend`,
    '--add-data', `${path.resolve('backend/speech_correspondence.py')}:backend`,
    '--add-data', `${path.resolve('backend/learning_provenance.py')}:backend`,
    '--add-data', `${path.resolve('backend/paired_fades.py')}:backend`, '--add-data', `${path.resolve('backend/paired_cross_transitions.py')}:backend`, '--add-data', `${path.resolve('backend/paired_framing.py')}:backend`,
    '--add-data', `${path.resolve('backend/learned_dialogue_reprise.py')}:backend`,
    '--add-data', `${path.resolve('backend/alignment_worker.py')}:backend`, '--add-data', `${path.resolve('backend/episode_edit_worker.py')}:backend`, '--add-data', `${path.resolve('backend/ctc_alignment.py')}:backend`, '--collect-data', 'tzdata', 'scripts/sidecar_entry.py'],
    { env, stdio: 'inherit', windowsHide: true });
  if (build.status !== 0) throw new Error('Python 런타임 빌드 실패. .build/python-tools에 pyinstaller를 설치하세요.');
  if (process.env.AICUT_SIDECAR_ONLY === '1') {
    console.log('Python 런타임 빌드 완료: .build/sidecar/aicut-runtime.exe');
    return;
  }
  // Stage only application files, keeping models, databases and development tools out of releases.
  const stage = path.resolve('.build/desktop-app');
  mkdirSync(stage, { recursive: true });
  cpSync('desktop', path.join(stage, 'desktop'), { recursive: true });
  const source = require('../package.json');
  writeFileSync(path.join(stage, 'package.json'), JSON.stringify({
    name: 'aicut-studio', version: source.version, main: 'desktop/main.cjs',
    description: 'AICUT local video production studio', author: 'AICUT',
  }, null, 2));
  const { packager } = await import('@electron/packager');
  const outputs = await packager({
    dir: stage, name: 'AICUT', platform: 'win32', arch: 'x64',
    electronVersion: require('electron/package.json').version,
    out: path.resolve(process.env.AICUT_RELEASE_DIR || 'release'), overwrite: true, asar: true,
    extraResource: [path.resolve('.build/sidecar/aicut-runtime.exe')],
  });
  const { stageInstaller } = require('./windows-installer/stage.cjs');
  for (const output of outputs) {
    copyFileSync('docs/DESKTOP.ko.md', path.join(output, '사용방법.md'));
    stageInstaller(output, source.version);
  }
  console.log(`Windows 실행 폴더: ${outputs.join(', ')} (설치: 폴더 안 install.cmd)`);
}
main().catch(error => { console.error(error); process.exitCode = 1; });
