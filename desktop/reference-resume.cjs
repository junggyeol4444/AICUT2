const { existsSync } = require('node:fs');
const { requiredLocalModels } = require('./local-ai.cjs');

async function preparePendingReferenceModels(databasePath, localAI) {
  if (!existsSync(databasePath)) return;
  // The runtime scheduler can claim an interrupted job as soon as it starts.
  // Read only its recorded model selections before starting the sidecar.
  const { DatabaseSync } = require('node:sqlite');
  const db = new DatabaseSync(databasePath, { readOnly: true });
  let rows;
  try {
    if (!db.prepare("SELECT 1 FROM sqlite_master WHERE type='table' AND name='reference_analysis_jobs'").get()) return;
    rows = db.prepare(`SELECT DISTINCT model,vision_model FROM reference_analysis_jobs
      WHERE status IN ('QUEUED','RUNNING')`).all();
  } finally {
    db.close();
  }
  const models = new Map();
  for (const row of rows) {
    const required = requiredLocalModels('/reference-queue', { method: 'POST' },
      { ollama_model: row.model, vision_model: row.vision_model });
    for (const model of required) models.set(model.name, model);
  }
  if (models.size) await localAI.ensure([...models.values()]);
}

module.exports = { preparePendingReferenceModels };
