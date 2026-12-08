const { test } = require('node:test');
const assert = require('node:assert/strict');
const childProcess = require('node:child_process');

test('macOS launches the application bundle with the complete Electron argument list', { skip: process.platform !== 'darwin' }, t => {
  const open = t.mock.method(childProcess, 'execFileSync', () => {});
  const spawn = t.mock.method(childProcess, 'spawn', () => ({ unref() {} }));
  const DesktopPool = require('../src/desktop-pool');
  const bundle = '/Applications/Nami Work.app';
  for (const executablePath of [bundle, bundle + '/Contents/MacOS/Namiwork']) {
    const pool = new DesktopPool({ executablePath, cdpPort: 9322, userDataDir: '/tmp/profile A', launchArgs: ['--example=a b'] });
    pool._spawnClient();
    assert.equal(spawn.mock.callCount(), 0);
    const [command, args] = open.mock.calls.at(-1).arguments;
    assert.equal(command, '/usr/bin/open');
    assert.deepEqual(args, ['-a', bundle, '--args', '--remote-debugging-port=9322', '--user-data-dir=/tmp/profile A', '--example=a b']);
    assert.equal(pool._launched, true);
  }
  open.mock.mockImplementation(() => { throw new Error('LaunchServices failed'); });
  const failed = new DesktopPool({ executablePath: bundle });
  assert.throws(() => failed._spawnClient(), /LaunchServices failed/);
  assert.equal(failed._launched, false);
});
