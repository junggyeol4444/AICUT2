import test from 'node:test';
import assert from 'node:assert/strict';
import * as data from '../src/data.js';

test('pipeline includes the mandatory human review gate', () => {
  assert.deepEqual(data.PIPELINE.map(stage => stage.key), [
    'PARSING', 'UNDERSTANDING', 'DISCOVERING', 'EVALUATING',
    'PLANNING', 'RENDERING', 'REVIEW_PENDING'
  ]);
});

test('the app ships no sample projects, candidates, logs or calibration results', () => {
  // Screens show only saved measurements and real projects; the old demo data was unused.
  assert.deepEqual(Object.keys(data), ['PIPELINE']);
});
