import test from 'node:test';
import assert from 'node:assert/strict';
import { selectEpisode, canPublish } from '../src/episode.js';
import policy from '../desktop/policy.cjs';

test('review targets an episode belonging to the selected candidate only', () => {
  const episodes = [{episode_id:'one',candidate_ids:['a']},{episode_id:'two',candidate_ids:['b']}];
  assert.equal(selectEpisode(episodes,'b','one').episode_id,'two');
  assert.equal(selectEpisode(episodes,'missing'),null);
});
test('publishing requires completed output, not a simulation', () => {
  assert.equal(canPublish({render_status:'PENDING'}),false);
  assert.equal(canPublish({render_status:'COMPLETE'}),false);
  assert.equal(canPublish({render_status:'COMPLETE',output_mp4_path:'movie.mp4'}),true);
});
test('desktop API bridge rejects external URLs, traversal and unsupported methods', () => {
  for(const route of ['https://example.com','//example.com','/../secret','/projects#x']) {
    assert.throws(()=>policy.validateRequest(route));
  }
  assert.throws(()=>policy.validateRequest('/projects',{method:'DELETE'}));
  assert.deepEqual(policy.validateRequest('/projects',{method:'POST',body:'{}',headers:{Authorization:'bad'}}),{method:'POST',body:'{}'});
});
