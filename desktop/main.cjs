const { app, BrowserWindow, ipcMain, dialog, shell, Menu, safeStorage, powerSaveBlocker } = require('electron');
const { spawn } = require('node:child_process');
const { randomBytes } = require('node:crypto');
const { mkdirSync, appendFileSync, statSync, accessSync, constants, writeFileSync, readFileSync, existsSync, renameSync } = require('node:fs');
const path = require('node:path');
const readline = require('node:readline');
const { validateRequest, userPaths } = require('./policy.cjs');
const { chooseStartup } = require('./editors.cjs');
const { createLocalAI, needsLocalAI, requiredLocalModels } = require('./local-ai.cjs');
const { preparePendingReferenceModels } = require('./reference-resume.cjs');
const { createAwakeKeeper } = require('./awake.cjs');
const { parseRepository, checkForUpdate, releasePage } = require('./update.cjs');

let child, window, origin, awake, stopping = false, stopped = false;
let restartCount = 0;
function readProfile() {
  const file=path.join(app.getPath('userData'),'profile.json');
  if(!existsSync(file))return {name:'로컬 워크스페이스',language:'ko'};
  return JSON.parse(readFileSync(file,'utf8'));
}
function updateFile() { return path.join(app.getPath('userData'), 'update.json'); }
function readUpdateSettings() {
  if (!existsSync(updateFile())) return { repository: '', check_on_start: false };
  const value = JSON.parse(readFileSync(updateFile(), 'utf8'));
  return { repository: typeof value.repository === 'string' ? value.repository : '', check_on_start: value.check_on_start === true };
}
function setMenus(language='ko') {
  const ko=language==='ko';
  const item=(label,en,role)=>({label:ko?label:en,role});
  Menu.setApplicationMenu(Menu.buildFromTemplate([
    {label:ko?'파일':'File',submenu:[{label:ko?'프로필 및 계정':'Profile and accounts',click:()=>window?.webContents.send('aicut:navigate','profile')},{type:'separator'},item('닫기','Close','close'),item('종료','Quit','quit')]},
    {label:ko?'편집':'Edit',submenu:[item('실행 취소','Undo','undo'),item('다시 실행','Redo','redo'),{type:'separator'},item('잘라내기','Cut','cut'),item('복사','Copy','copy'),item('붙여넣기','Paste','paste'),item('모두 선택','Select all','selectAll')]},
    {label:ko?'보기':'View',submenu:[item('새로고침','Reload','reload'),item('확대','Zoom in','zoomIn'),item('축소','Zoom out','zoomOut'),item('원래 크기','Actual size','resetZoom'),item('전체 화면','Fullscreen','togglefullscreen')]},
    {label:ko?'창':'Window',submenu:[item('최소화','Minimize','minimize'),item('확대/복원','Zoom','zoom')]},
  ]));
}
const smoke = process.argv.includes('--smoke-test');
if (smoke) app.setPath('userData', path.join(require('node:os').tmpdir(), `aicut-smoke-${process.pid}`));
const key = randomBytes(32).toString('hex');
const root = path.resolve(__dirname, '..');
function showEditorGuide(editor) {
  return new Promise(resolve => {
    const guide = new BrowserWindow({width:520,height:270,alwaysOnTop:true,resizable:false,
      title:'AICUT · 영상 선택 대기',webPreferences:{sandbox:true,contextIsolation:true,nodeIntegration:false}});
    guide.setMenu(null);
    const name=editor.name.replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
    guide.loadURL('data:text/html;charset=utf-8,'+encodeURIComponent(`<!doctype html><html lang="ko"><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'"><title>AICUT · 영상 선택 대기</title><body style="background:#17202c;color:#fff;font:16px 'Malgun Gothic',sans-serif;padding:20px"><h2>프로젝트와 영상을 선택해 주세요.</h2><p>${name}에서 프로젝트를 열고 영상을 가져오세요.</p><p style="color:#b8c6d8;font-size:13px">안내는 자동으로 닫히지 않습니다. 현재 편집기의 선택 완료 여부는 자동 확인하지 못하므로, 준비 후 이 안내창을 직접 닫아 주세요.</p></body></html>`));
    guide.webContents.setWindowOpenHandler(()=>({action:'deny'}));
    guide.on('closed',resolve);
  });
}

async function startSidecar(localAI) {
  const data = app.getPath('userData');
  const paths = userPaths(data);
  Object.values(paths).forEach(value => mkdirSync(value, { recursive: true }));
  const databasePath = path.join(data, 'aicut.db');
  try {
    await preparePendingReferenceModels(databasePath, localAI);
  } catch (error) {
    // The app must still open so the user can fix a missing model. Each
    // queued reference reports its own outcome independently in the workspace.
    appendFileSync(path.join(paths.logs, 'sidecar.log'), `레퍼런스 분석 재개 준비: ${error.message}\n`);
  }
  const accountKeyPath=path.join(data,'account-key.bin');
  let accountKey='';
  if(safeStorage.isEncryptionAvailable()) {
    if(existsSync(accountKeyPath))accountKey=safeStorage.decryptString(readFileSync(accountKeyPath));
    else {accountKey=randomBytes(32).toString('hex');writeFileSync(accountKeyPath,safeStorage.encryptString(accountKey));}
  }
  const python = process.env.AICUT_PYTHON || (process.platform === 'win32' ? 'python' : 'python3');
  const executable = app.isPackaged ? path.join(process.resourcesPath, 'aicut-runtime.exe') : python;
  const args = app.isPackaged ? [] : ['-X', 'utf8', '-u', '-m', 'backend.desktop'];
  const modelEnvironment = {};
  const settingsFile = path.join(data, 'settings.json');
  if (existsSync(settingsFile)) {
    const modelDirectory = JSON.parse(readFileSync(settingsFile, 'utf8')).model_download_directory;
    if (modelDirectory && path.isAbsolute(modelDirectory)) {
      modelEnvironment.HF_HOME = path.join(modelDirectory, '.cache', 'huggingface');
      modelEnvironment.HF_HUB_CACHE = path.join(modelEnvironment.HF_HOME, 'hub');
      modelEnvironment.HF_XET_CACHE = path.join(modelEnvironment.HF_HOME, 'xet');
    }
  }
  child = spawn(executable, args, {
    cwd: app.isPackaged ? data : root, windowsHide: true,
    env: { ...process.env, ...modelEnvironment, PYTHONUTF8: '1', AICUT_ACCOUNT_KEY: accountKey, AICUT_API_KEY: key, AICUT_DB: databasePath,
      AICUT_OUTPUT_DIR: paths.outputs, AICUT_ARTIFACT_DIR: paths.artifacts, AICUT_BACKUP_DIR: paths.backups,
      AICUT_SETTINGS_FILE: path.join(data, 'settings.json') },
    stdio: ['pipe', 'pipe', 'pipe'],
  });
  const processChild = child;
  let stderrTail = '';
  processChild.stderr.on('data', chunk => {
    appendFileSync(path.join(paths.logs, 'sidecar.log'), chunk);
    stderrTail = (stderrTail + chunk.toString('utf8')).slice(-4000);
  });
  await new Promise((resolve, reject) => {
    const timer = setTimeout(() => {
      processChild.kill();
      reject(new Error('Python runtime startup timed out'));
    }, 30000);
    const fail = error => { clearTimeout(timer); reject(error); };
    processChild.once('error', fail);
    // Show the runtime's own last error line (for example a database upgrade that was rolled back).
    const reason = () => stderrTail.trim().split(/\r?\n/).pop()?.replace(/^[\w.]+Error: /, '') || '';
    processChild.once('exit', code => fail(new Error(`Python runtime exited (${code})${reason() ? `\n${reason()}` : ''}`)));
    const lines = readline.createInterface({ input: processChild.stdout });
    lines.on('line', line => {
      try {
        const info = JSON.parse(line);
        if (Number.isInteger(info.port) && info.port > 0 && info.port < 65536) {
          origin = `http://127.0.0.1:${info.port}`;
          clearTimeout(timer);
          resolve();
        }
      } catch { /* Runtime diagnostic line. */ }
    });
  });
  processChild.once('exit', async () => {
    if (stopping || smoke) return;
    origin = null;
    if (restartCount++ >= 2) {
      dialog.showErrorBox('AICUT', 'Python 런타임이 반복 종료되었습니다. 앱을 다시 시작하세요.');
      return;
    }
    try { await startSidecar(localAI); if (window) await window.loadURL(origin); }
    catch (error) { dialog.showErrorBox('AICUT', error.message); }
  });
}

function trusted(event) {
  if (!window || event.sender !== window.webContents || event.senderFrame !== window.webContents.mainFrame
      || !origin || new URL(event.senderFrame.url).origin !== origin) throw new Error('Untrusted IPC sender');
}

if (!app.requestSingleInstanceLock()) app.quit();
else {
  app.on('second-instance', () => { if (window) { window.restore(); window.focus(); } });
  app.whenReady().then(async () => {
    try {
      setMenus(readProfile().language);
      ipcMain.handle('aicut:profile', (event, changes) => {
        trusted(event);
        if(changes===undefined)return readProfile();
        if(!changes||typeof changes.name!=='string'||!changes.name.trim()||changes.name.length>80||!['ko','en'].includes(changes.language))throw Error('프로필 이름과 언어를 확인하세요.');
        const value={name:changes.name.trim(),language:changes.language};
        const file=path.join(app.getPath('userData'),'profile.json');
        writeFileSync(file+'.tmp',JSON.stringify(value));renameSync(file+'.tmp',file);
        setMenus(value.language);return value;
      });
      ipcMain.handle('aicut:open-account-url',async(event,url)=>{
        trusted(event);const parsed=new URL(url);
        if(parsed.protocol!=='https:'||!['accounts.google.com','www.tiktok.com','www.facebook.com','www.instagram.com'].includes(parsed.hostname)||parsed.username||parsed.password)throw Error('허용되지 않은 인증 주소입니다.');
        await shell.openExternal(parsed.href);
      });
      ipcMain.handle('aicut:update-settings', (event, changes) => {
        trusted(event);
        if (changes === undefined) return readUpdateSettings();
        if (!changes || typeof changes.check_on_start !== 'boolean') throw Error('업데이트 설정을 확인하세요.');
        const value = { repository: changes.repository ? parseRepository(changes.repository) : '', check_on_start: changes.check_on_start };
        writeFileSync(updateFile() + '.tmp', JSON.stringify(value)); renameSync(updateFile() + '.tmp', updateFile());
        return value;
      });
      ipcMain.handle('aicut:check-update', async event => {
        trusted(event);
        const { repository } = readUpdateSettings();
        if (!repository) throw Error('업데이트를 확인할 GitHub 저장소를 먼저 저장하세요.');
        return checkForUpdate({ repository, current: app.getVersion() });
      });
      ipcMain.handle('aicut:open-release', async (event, url) => {
        trusted(event);
        await shell.openExternal(releasePage(readUpdateSettings().repository, url));
      });
      ipcMain.handle('aicut:open-learning-youtube',async(event,url)=>{
        trusted(event);
        if(typeof url!=='string'||!/^https:\/\/www\.youtube\.com\/watch\?v=[A-Za-z0-9_-]{11}&t=\d+$/.test(url))throw Error('유효한 학습 영상 주소가 아닙니다.');
        await shell.openExternal(url);
      });
      if (!smoke && !await chooseStartup({ dialog, spawn, showEditorGuide })) { app.quit(); return; }
      const localAI = createLocalAI({ spawn, home: app.getPath('home'), localAppData: process.env.LOCALAPPDATA });
      await startSidecar(localAI);
      ipcMain.handle('aicut:request', async (event, route, options) => {
        trusted(event);
        const request = validateRequest(route, options);
        const settingsPath = path.join(app.getPath('userData'), 'settings.json');
        const settings = existsSync(settingsPath) ? JSON.parse(readFileSync(settingsPath, 'utf8')) : {};
        if (needsLocalAI(route, request, settings)) {
          try { await localAI.ensure(requiredLocalModels(route, request, settings)); }
          catch (error) { return { ok: false, status: 503, payload: { error: 'local_ai_unavailable', message: error.message } }; }
        }
        const response = await fetch(`${origin}/api${route}`, {
          ...request, redirect: 'error',
          headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${key}` },
        });
        const payload = await response.json();
        return { ok: response.ok, status: response.status, payload };
      });
      ipcMain.handle('aicut:open-output', async (event, projectId, episodeId) => {
        trusted(event);
        if (![projectId,episodeId].every(id=>typeof id==='string' && /^[a-zA-Z0-9-]+$/.test(id))) throw new Error('잘못된 영상 ID');
        const response = await fetch(`${origin}/api/projects/${projectId}/episodes`, {headers:{Authorization:`Bearer ${key}`},redirect:'error'});
        if (!response.ok) throw new Error('영상 정보를 읽지 못했습니다.');
        const episode = (await response.json()).find(e=>e.episode_id===episodeId);
        const file = episode?.output_mp4_path;
        if (episode?.render_status!=='COMPLETE' || !file || path.extname(file).toLowerCase()!=='.mp4' || !statSync(file).isFile()) throw new Error('완성된 영상이 없습니다.');
        const error = await shell.openPath(file);
        if (error) throw new Error(error);
      });
      ipcMain.handle('aicut:select-output', async event => {
        trusted(event);
        const result = await dialog.showOpenDialog(window, {
          title: '완성 영상을 저장할 폴더를 선택하세요', properties: ['openDirectory', 'createDirectory'],
        });
        if (result.canceled) return null;
        const selected = result.filePaths[0];
        if (!statSync(selected).isDirectory()) throw new Error('저장 폴더를 선택하세요.');
        accessSync(selected, constants.W_OK);
        return selected;
      });
      ipcMain.handle('aicut:select-audio', async event => {
        trusted(event);
        const result=await dialog.showOpenDialog(window,{properties:['openFile'],filters:[{name:'음악·효과음',extensions:['wav','mp3','flac','m4a','ogg']}]});
        if(result.canceled)return null;
        const selected=result.filePaths[0];
        if(!statSync(selected).isFile())throw Error('오디오 파일을 선택하세요.');
        accessSync(selected,constants.R_OK);
        return selected;
      });
      ipcMain.handle('aicut:select-media', async event => {
        trusted(event);
        const result = await dialog.showOpenDialog(window, {
          properties: ['openFile'], filters: [{ name: '방송 영상', extensions: ['mp4', 'mkv', 'mov', 'webm'] }],
        });
        if (result.canceled) return null;
        const selected = result.filePaths[0];
        if (!statSync(selected).isFile()) throw new Error('영상 파일을 선택하세요.');
        accessSync(selected, constants.R_OK);
        return selected;
      });
      window = new BrowserWindow({ show: !smoke, width: 1440, height: 960, webPreferences: {
        preload: path.join(__dirname, 'preload.cjs'), contextIsolation: true, nodeIntegration: false, sandbox: true,
        backgroundThrottling: !smoke, offscreen: smoke,
      } });
      window.webContents.setWindowOpenHandler(() => ({ action: 'deny' }));
      window.webContents.on('will-navigate', (event, url) => {
        if (new URL(url).origin !== origin) event.preventDefault();
      });
      await window.loadURL(origin);
      if (!smoke) {
        const logs = userPaths(app.getPath('userData')).logs;
        awake = createAwakeKeeper({ blocker: powerSaveBlocker,
          check: async () => {
            if (!origin) throw new Error('runtime unavailable');
            const response = await fetch(`${origin}/api/runtime/activity`, {headers:{Authorization:`Bearer ${key}`},redirect:'error'});
            if (!response.ok) throw new Error(`activity ${response.status}`);
            return response.json();
          },
          log: line => appendFileSync(path.join(logs, 'sidecar.log'), `${new Date().toISOString()} ${line}\n`) });
        awake.start();
      }
      if (smoke) {
        const result = await window.webContents.executeJavaScript(`(async () => {
          const request = async path => {
            const result = await window.aicutDesktop.request(path);
            if (!result.ok) throw new Error(result.payload.message || result.payload.error);
            return result.payload;
          };
          const health = await request('/health');
          const projects = await request('/projects');
          const references = await request('/references');
          const environment = await request('/runtime/environment');
          document.querySelector('[data-action="new-project"]').click();
          return { health: health.status, projects: projects.length, references: references.length,
            environment: Boolean(environment.settings && environment.tools.ffmpeg && environment.tools.gpu),
            nodeExposed: typeof window.require !== 'undefined',
            filePicker: typeof window.aicutDesktop.selectMedia === 'function' && Boolean(document.querySelector('[data-action="select-media"]')),
            rendered: Boolean(document.querySelector('#page h1')) };
        })()`);
        if (result.health !== 'ok' || result.nodeExposed || !result.rendered || !result.filePicker || !result.environment) {
          throw new Error(`Smoke test failed: ${JSON.stringify(result)}`);
        }
        console.log(`AICUT_SMOKE_OK ${JSON.stringify(result)}`);
        if (process.env.AICUT_SMOKE_SCREENSHOT) {
          await window.webContents.executeJavaScript(`(async()=>{
            document.querySelector('[data-close]').click();
            document.querySelector('[data-view="settings"]').click();
            for(let i=0;i<150;i++){
              if(document.querySelector('#env-model')){
                await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));
                return;
              }
              await new Promise(resolve=>setTimeout(resolve,100));
            }
            throw new Error('Settings UI did not load');
          })()`);
          writeFileSync(process.env.AICUT_SMOKE_SCREENSHOT, (await window.webContents.capturePage()).toPNG());
        }
        app.quit();
      }
    } catch (error) {
      if (smoke) { console.error(error); process.exitCode = 1; app.quit(); return; }
      dialog.showErrorBox('AICUT 시작 실패', `${error.message}\nAICUT_PYTHON에 Python 실행 파일 경로를 지정하세요.`);
      app.quit();
    }
  });
  app.on('window-all-closed', () => app.quit());
  app.on('before-quit', event => {
    awake?.stop();
    if (stopped || !child || !child.pid || child.exitCode !== null || child.signalCode !== null) return;
    event.preventDefault();
    if (stopping) return;
    stopping = true;
    child.once('exit', () => { stopped = true; app.quit(); });
    child.stdin.on('error', () => {});
    child.stdin.end('shutdown\n');
  });
}
