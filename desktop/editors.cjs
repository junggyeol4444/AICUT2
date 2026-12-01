const fs = require('node:fs');
const path = require('node:path');

function installedEditors(programFiles = process.env.ProgramFiles || 'C:\\Program Files', exists = fs.existsSync, directories = fs.readdirSync) {
  const candidates = [{ id: 'resolve', name: 'DaVinci Resolve', executable: path.join(programFiles, 'Blackmagic Design', 'DaVinci Resolve', 'Resolve.exe') }];
  for (const [folder, prefix, executable, name] of [
    ['Adobe', 'Adobe Premiere Pro', 'Adobe Premiere Pro.exe', 'Adobe Premiere Pro'],
    ['Blender Foundation', 'Blender', 'blender.exe', 'Blender'],
  ]) {
    const parent = path.join(programFiles, folder);
    let entries = [];
    try { entries = directories(parent); } catch { /* Not installed. */ }
    for (const entry of entries.filter(value => value.startsWith(prefix)).sort().reverse()) {
      candidates.push({ id: `${folder}/${entry}`, name: `${name} (${entry})`, executable: path.join(parent, entry, executable) });
    }
  }
  return candidates.filter(editor => exists(editor.executable));
}

async function chooseStartup({ dialog, spawn, discover = installedEditors, showEditorGuide }) {
  for (;;) {
    const mode = await dialog.showMessageBox({
      type: 'question', title: 'AICUT · 실행 방식', message: '어디에서 작업하시겠어요?',
      detail: '프로그램에서 실행하거나, 사용할 편집기를 선택하세요.',
      buttons: ['프로그램에서 실행', '편집기에서 실행', '종료'], defaultId: 0, cancelId: 2, noLink: true,
    });
    if (mode.response === 2) return false;
    if (mode.response === 0) {
      return true;
    }
    const editors = discover();
    if (!editors.length) {
      await dialog.showMessageBox({ type: 'info', title: 'AICUT', message: '설치된 편집기를 찾지 못했습니다.',
        detail: '현재 Windows 기본 설치 경로의 DaVinci Resolve, Premiere Pro, Blender를 확인합니다.', buttons: ['돌아가기'] });
      continue;
    }
    const selected = await dialog.showMessageBox({ type: 'question', title: 'AICUT · 편집기 선택',
      message: '사용할 편집기를 선택해 주세요.',
      detail: '편집기를 실행합니다. AICUT 정식 다빈치 플러그인 실행에는 Resolve Studio가 필요합니다.',
      buttons: [...editors.map(editor => editor.name), '돌아가기'], defaultId: 0, cancelId: editors.length, noLink: true });
    const editor = editors[selected.response];
    if (!editor) continue;
    try {
      await new Promise((resolve, reject) => {
        const process = spawn(editor.executable, [], { detached: true, stdio: 'ignore', windowsHide: false, shell: false });
        process.once('error', reject);
        process.once('spawn', () => { process.unref(); resolve(); });
      });
      await showEditorGuide(editor);
      return false;
    } catch (error) {
      await dialog.showMessageBox({ type: 'error', title: '편집기 실행 실패', message: editor.name,
        detail: error.message, buttons: ['다시 선택'] });
    }
  }
}
module.exports = { installedEditors, chooseStartup };
