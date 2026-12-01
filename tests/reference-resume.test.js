import assert from 'node:assert/strict';
import { existsSync, mkdtempSync, rmSync } from 'node:fs';
import { createRequire } from 'node:module';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import test from 'node:test';

const { preparePendingReferenceModels } = createRequire(import.meta.url)('../desktop/reference-resume.cjs');

test('an empty workspace or reviewed history does not contact the model service', async t => {
  const root = mkdtempSync(path.join(tmpdir(),'aicut-reference-resume-'));
  t.after(()=>rmSync(root,{recursive:true,force:true}));
  const file = path.join(root,'workspace.db');
  const ai = { ensure: () => assert.fail('no pending work') };
  await preparePendingReferenceModels(file,ai);
  assert.equal(existsSync(file),false);
  const db = new DatabaseSync(file);
  try {
    await preparePendingReferenceModels(file,ai);
    db.exec('CREATE TABLE reference_analysis_jobs(model TEXT,vision_model TEXT,status TEXT)');
    for (const status of ['SAVED','READY','FAILED','DISCARDED']) {
      db.prepare('INSERT INTO reference_analysis_jobs VALUES(?,?,?)').run('old','vision',status);
    }
    await preparePendingReferenceModels(file,ai);
  } finally { db.close(); }
});

test('queued and interrupted jobs use saved names without modifying any job', async t => {
  const root = mkdtempSync(path.join(tmpdir(),'aicut-reference-resume-'));
  t.after(()=>rmSync(root,{recursive:true,force:true}));
  const file = path.join(root,'workspace.db');
  const db = new DatabaseSync(file);
  try {
    db.exec('CREATE TABLE reference_analysis_jobs(model TEXT,vision_model TEXT,status TEXT)');
    const insert = db.prepare('INSERT INTO reference_analysis_jobs VALUES(?,?,?)');
    insert.run('writer:7b','vision:3b','QUEUED');
    insert.run('writer:7b','vision:3b','QUEUED');
    insert.run('writer:14b','vision:3b','RUNNING');
    insert.run('old:7b','old:3b','READY');
    const all = db.prepare('SELECT * FROM reference_analysis_jobs ORDER BY rowid');
    const before = all.all();
    let calls = 0;
    await preparePendingReferenceModels(file,{ensure:async models=>{
      calls++;
      assert.deepEqual(models.map(model=>model.name).sort(),['vision:3b','writer:14b','writer:7b']);
    }});
    assert.equal(calls,1);
    assert.deepEqual(all.all(),before);
  } finally { db.close(); }
});
