const { test } = require('node:test');
const assert = require('node:assert/strict');
const DesktopRunner = require('../src/desktop-runner');

test('desktop runner completes one task before starting the next by default', async () => {
  const runner = Object.create(DesktopRunner.prototype);
  let completed = 0;
  let violatedOrder = false;
  const started = [];
  Object.assign(runner, {
    platform: {},
    execution: { sendIntervalMs: 0, desktopPatrolMs: 1, responseTimeout: 1000 },
    logger: null,
    _log() {},
    _warn() {},
    _sleep: async () => {},
    _focus: async () => {},
    _openCleanConversation: async () => true,
    _sendOne: async task => {
      started.push(task.caseId);
      if (task.caseId === 'B' && completed !== 1) violatedOrder = true;
    },
    _bindTaskConversation: async task => {
      task.sessionKey = `https://work.n.cn:${task.caseId}`;
      task.sessionId = task.caseId;
    },
    _currentSelectedIndex: async () => 0,
    _conversationKey: async () => 'https://work.n.cn:A',
    _readItemRunning: async () => false,
    _switchToTask: async () => true,
    _probeState: async () => ({ generating: false, footerN: 1, hasBubble: true, txt: '完成' }),
    _finishTask: async task => { task.status = 'done'; completed++; },
  });
  runner.dr = {
    _captureTurnState: () => ({}),
    _restoreTurnState() {},
    _dismissConfirmDialogs: async () => false,
    _settleCompletion: async () => true,
  };

  await runner.runConcurrent([
    { caseId: 'A', question: '第一条' },
    { caseId: 'B', question: '第二条' },
  ]);
  assert.deepEqual(started, ['A', 'B']);
  assert.equal(completed, 2);
  assert.equal(violatedOrder, false, '第二条任务必须等第一条完成后再启动');
});
