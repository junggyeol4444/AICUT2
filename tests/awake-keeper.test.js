import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';

const { createAwakeKeeper } = createRequire(import.meta.url)('../desktop/awake.cjs');

function fakeBlocker() {
  const started = new Set(); let next = 1; const calls = [];
  return { calls, start(type) { calls.push(['start', type]); started.add(next); return next++; },
    stop(id) { calls.push(['stop', id]); started.delete(id); }, isStarted: id => started.has(id) };
}

test('keeps the PC awake only while the runtime reports long work', async () => {
  const blocker = fakeBlocker(), lines = [];
  const states = [{busy:false,kinds:[]}, {busy:true,kinds:['analysis']}, {busy:true,kinds:['analysis','upload']}, {busy:false,kinds:[]}];
  const keeper = createAwakeKeeper({blocker, check: async () => states.shift(), setTimer: () => 1, clearTimer: () => {}, log: line => lines.push(line)});
  await keeper.start();
  assert.equal(keeper.active, false);
  await keeper.poll();
  assert.equal(keeper.active, true);
  await keeper.poll();
  await keeper.poll();
  assert.equal(keeper.active, false);
  assert.deepEqual(blocker.calls, [['start','prevent-app-suspension'], ['stop',1]]);
  assert.match(lines[0], /analysis/);
});

test('a runtime that stops answering releases the blocker after repeated misses, and quitting releases it', async () => {
  const blocker = fakeBlocker();
  let answer = {busy:true,kinds:['request']};
  const keeper = createAwakeKeeper({blocker, check: async () => { if (!answer) throw new Error('down'); return answer; },
    setTimer: () => 1, clearTimer: () => {}});
  await keeper.start();
  answer = null;
  await keeper.poll(); await keeper.poll();
  assert.equal(keeper.active, true);
  await keeper.poll();
  assert.equal(keeper.active, false);
  answer = {busy:true,kinds:['render']};
  await keeper.poll();
  assert.equal(keeper.active, true);
  keeper.stop();
  assert.equal(keeper.active, false);
  assert.equal(blocker.calls.filter(([kind]) => kind === 'start').length, 2);
});
