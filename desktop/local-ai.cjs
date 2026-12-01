const path = require('node:path');
const fs = require('node:fs');

function modelDirectory({ home, localAppData, env = process.env, exists = fs.existsSync }) {
  let directory = env.OLLAMA_MODELS;
  if (!directory) {
    const database = [localAppData, path.join(home, 'AppData', 'Local')].filter(Boolean)
      .map(root => path.join(root, 'Ollama', 'db.sqlite')).find(exists);
    if (database) {
      const { DatabaseSync } = require('node:sqlite');
      let db;
      try {
        db = new DatabaseSync(database, { readOnly: true });
        directory = db.prepare('SELECT models FROM settings WHERE id=1').get()?.models;
      } catch {
        throw new Error('Ollama의 기존 모델 저장 위치를 읽지 못했습니다. 저장 위치를 확인해 주세요.');
      } finally { db?.close(); }
    }
  }
  directory = directory || path.join(home, '.ollama', 'models');
  if (!path.isAbsolute(directory) || !exists(directory)) {
    throw new Error('Ollama의 기존 모델 폴더를 찾지 못했습니다. 모델 저장 위치를 확인해 주세요.');
  }
  return directory;
}

function createLocalAI({ spawn, home, localAppData, fetch = globalThis.fetch,
  exists = fs.existsSync, sleep = ms => new Promise(resolve => setTimeout(resolve, ms)),
  attempts = 45, env = process.env, resolveDirectory = modelDirectory }) {
  let pending;
  async function reachable() {
    try {
      const response = await fetch('http://127.0.0.1:11434/api/tags', {
        redirect: 'error', signal: AbortSignal.timeout(1500),
      });
      return response.ok && Array.isArray((await response.json()).models);
    } catch { return false; }
  }
  async function start() {
    if (await reachable()) return;
    // Read the app's existing store before launching only its headless server.
    // Never launch the GUI or silently switch to a new/default model store.
    const executable = [localAppData, path.join(home, 'AppData', 'Local')]
      .filter(Boolean).map(root => path.join(root, 'Programs', 'Ollama', 'ollama.exe'))
      .find(exists);
    if (!executable) throw new Error('로컬 AI 실행기 Ollama를 찾지 못했습니다. Ollama를 실행한 뒤 다시 시도하세요.');
    const directory = resolveDirectory({ home, localAppData, env, exists });
    await new Promise((resolve, reject) => {
      const child = spawn(executable, ['serve'], { shell: false, windowsHide: true, detached: true, stdio: 'ignore',
        env: { ...env, OLLAMA_HOST: '127.0.0.1:11434', OLLAMA_MODELS: directory } });
      child.once('error', () => reject(new Error('Ollama를 시작하지 못했습니다. 설치된 Ollama를 직접 실행해 주세요.')));
      child.once('spawn', () => { child.unref(); resolve(); });
    });
    for (let i = 0; i < attempts; i++) {
      if (await reachable()) return;
      await sleep(1000);
    }
    throw new Error('Ollama가 아직 준비되지 않았습니다. Ollama 실행 상태를 확인한 뒤 다시 시도하세요.');
  }
  async function verifyModels(required) {
    if (!required.length) return;
    const malformed = required.filter(item => item.name !== item.name.trim() || !item.name.trim());
    if (malformed.length) {
      throw new Error(`${malformed.map(item => item.label).join('·')} 모델 이름의 앞뒤 공백을 지우고 다시 선택하세요.`);
    }
    let models;
    try {
      const response = await fetch('http://127.0.0.1:11434/api/tags', {
        redirect: 'error', signal: AbortSignal.timeout(1500),
      });
      if (!response.ok) throw new Error('model list failed');
      models = (await response.json()).models;
      if (!Array.isArray(models)) throw new Error('invalid model list');
      if (models.some(model => !model || typeof model !== 'object' ||
          !(canonicalModelName(model.name) || canonicalModelName(model.model)))) {
        throw new Error('invalid model entry');
      }
    } catch {
      throw new Error('실행 중인 로컬 AI 서버의 모델 목록을 확인하지 못했습니다. 서버 상태를 확인한 뒤 다시 시도하세요.');
    }
    const available = new Set(models.flatMap(model => [model?.name, model?.model])
      .map(canonicalModelName).filter(Boolean));
    const missing = required.filter(item => !available.has(canonicalModelName(item.name)));
    if (missing.length) {
      const names = missing.map(item => `${item.label} 모델 '${item.name}'`).join(', ');
      throw new Error(`실행 중인 로컬 AI 서버에서 ${names}을 찾지 못했습니다. 실행 환경에서 사용할 모델을 선택하거나, 현재 서버의 모델 저장 위치를 확인한 뒤 다시 시도하세요.`);
    }
  }
  return { async ensure(required = []) {
    if (!pending) pending = start().finally(() => { pending = undefined; });
    await pending;
    await verifyModels(required);
  } };
}

function canonicalModelName(value) {
  if (typeof value !== 'string' || !value.trim()) return '';
  let name = value.trim().toLowerCase();
  if (!name.split('/').at(-1).includes(':')) name += ':latest';
  return name;
}

function requiredLocalModels(route, request, settings = {}) {
  if (request.method !== 'POST') return [];
  let payload;
  try { payload = request.body === undefined ? {} : JSON.parse(request.body); }
  catch { return []; } // Let the API explain malformed JSON.
  if (!payload || typeof payload !== 'object' || Array.isArray(payload)) return [];
  let text = '', vision = '';
  if (/^\/projects\/[^/]+\/run$/.test(route)) {
    if (payload.render_only && !payload.options?.compose_longform) return [];
    text = typeof settings.ollama_model === 'string' ? settings.ollama_model : '';
    // stt_options only starts visual analysis when a content model is configured.
    vision = text && typeof settings.vision_model === 'string' ? settings.vision_model.trim() : '';
  } else if (route === '/reference-queue' || /^\/reference-queue\/[^/]+\/retry$/.test(route)) {
    text = typeof settings.ollama_model === 'string' ? settings.ollama_model.trim() : '';
    vision = typeof settings.vision_model === 'string' ? settings.vision_model.trim() : '';
    if (!text || !vision) return []; // The queue reports which setting is missing.
  } else if (route === '/learning/compare' && payload.analysis && typeof payload.analysis === 'object') {
    vision = typeof payload.analysis.vision_model === 'string' ? payload.analysis.vision_model : '';
    if (!vision.trim()) return []; // The API reports the missing selection.
    text = typeof settings.ollama_model === 'string' && settings.ollama_model
      ? settings.ollama_model : vision;
  }
  if (text && vision && canonicalModelName(text) === canonicalModelName(vision)) {
    return [{name:text,label:'내용 분석 및 화면 분석'}];
  }
  return [...(text ? [{name:text,label:'내용 분석'}] : []),
          ...(vision ? [{name:vision,label:'화면 분석'}] : [])];
}

function needsLocalAI(route, request, settings = {}) {
  return requiredLocalModels(route, request, settings).length > 0 ||
    (request.method === 'POST' && route === '/runtime/models/compare' &&
      Boolean(settings.ollama_model || settings.vision_model));
}
module.exports = { createLocalAI, needsLocalAI, modelDirectory, requiredLocalModels };
