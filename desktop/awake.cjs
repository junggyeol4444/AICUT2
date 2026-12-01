// Keeps the PC from going to sleep while the local runtime reports long work
// (analysis, rendering, learning, uploads). The display may still turn off.
function createAwakeKeeper({ blocker, check, interval = 15000, failuresBeforeRelease = 3,
  setTimer = setInterval, clearTimer = clearInterval, log = () => {} }) {
  let id = null, timer = null, polling = false, failures = 0;
  const release = reason => {
    if (id === null) return;
    if (blocker.isStarted(id)) blocker.stop(id);
    id = null;
    log(`절전 방지 해제: ${reason}`);
  };
  async function poll() {
    if (polling) return;
    polling = true;
    try {
      const activity = await check();
      failures = 0;
      const kinds = Array.isArray(activity?.kinds) ? activity.kinds : [];
      if (activity?.busy === true && id === null) {
        id = blocker.start('prevent-app-suspension');
        log(`절전 방지 시작: ${kinds.join(', ')}`);
      } else if (activity?.busy !== true) release('진행 중인 작업 없음');
    } catch {
      // A runtime restart can briefly refuse the check; give up after a few misses
      // so a crashed runtime does not keep the PC awake forever.
      if (++failures >= failuresBeforeRelease) release('작업 상태를 확인할 수 없음');
    } finally { polling = false; }
  }
  return {
    start() { if (!timer) timer = setTimer(poll, interval); return poll(); },
    stop() { if (timer) clearTimer(timer); timer = null; release('앱 종료'); },
    poll,
    get active() { return id !== null; },
  };
}

module.exports = { createAwakeKeeper };
