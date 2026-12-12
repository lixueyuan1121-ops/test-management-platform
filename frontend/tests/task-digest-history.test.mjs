import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { runInNewContext } from 'node:vm'
import { test } from 'node:test'
import { digestShareText } from '../src/utils/taskLedger.js'

const source = readFileSync(new URL('../src/components/TaskDigestDialog.vue', import.meta.url), 'utf8')
const script = source.split('<script setup>')[1].split('</script>')[0].replace(/^import .*\n/gm, '')
function dialog(role = 'member', overrides = {}) {
  const calls = []
  const ctx = {
    URL, AbortController, window: { location: { origin: 'https://platform.test' } },
    reactive: value => value, ref: value => ({ value }), computed: fn => ({ get value() { return fn() } }),
    onMounted() {}, onBeforeUnmount() {}, defineEmits: () => () => {},
    defineProps: () => ({ context: { project_id: 1, task_ids: [], report_date: '2026-11-12' } }),
    useAuthStore: () => ({ user: { id: 2 }, roleIn: () => role }),
    ElMessage: { success() {}, warning() {}, error() {} }, ElMessageBox: { confirm: async () => {} },
    saveTaskDigest: async data => { calls.push('save'); return data },
    publishTaskDigest: async data => { calls.push('publish'); return data },
    downloadText: () => calls.push('export'),
    digestShareText: (_draft, url) => url, navigator: { clipboard: { writeText: async text => calls.push(text) } },
  }
  Object.assign(ctx, overrides)
  runInNewContext(script + '\nthis.view = { draft, tab, restore, save, publish, exportDraft, shareUrl, copyLink, copyShareUrl, summaryVisible, summaryText, closeSummary, copying };', ctx)
  return { ...ctx.view, calls }
}
const report = { id: 10, project_id: 1, author_id: 1, author_name: '同事', task_ids: [],
  title: '日报', content: '历史正文', report_date: '2026-11-11' }

test('other authors reports open in preview and cannot be saved or published', async () => {
  const view = dialog()
  await view.restore(report)
  assert.equal(view.tab.value, 'preview')
  assert.equal(view.draft.content, '历史正文')
  await view.save(); await view.publish(); view.exportDraft('md')
  assert.deepEqual(view.calls, ['export'])
})

test('opening your own report after another author restores editing', async () => {
  const view = dialog()
  await view.restore(report)
  await view.restore({ ...report, id: 11, author_id: 2 })
  assert.equal(view.tab.value, 'edit')
  await view.save()
  assert.deepEqual(view.calls, ['save'])
})

test('project guests cannot save or publish even their earlier reports', async () => {
  const view = dialog('guest')
  await view.restore({ ...report, author_id: 2 })
  await view.save(); await view.publish()
  assert.deepEqual(view.calls, [])
})

test('administrators can edit and republish other authors reports without taking ownership', async () => {
  const view = dialog('admin')
  await view.restore(report)
  assert.equal(view.tab.value, 'edit')
  view.draft.title = '管理员修改标题'
  view.draft.content = '管理员补充正文'
  await view.save(); await view.publish()
  assert.deepEqual(view.calls, ['save', 'publish'])
  assert.equal(view.draft.author_id, 1)
})

test('unverified links stay hidden, verified public links are available for the current snapshot', async () => {
  const view = dialog('admin')
  for (const [share_link_type, share_path] of [
    ['direct', 'https://ns.chat.360.cn/zhaomi-so/client-up/demo/index.html'],
    ['platform', '/d/existing'],
    ['pending', null],
  ]) {
    await view.restore({ ...report, share_link_type, share_path })
    assert.equal(view.shareUrl.value, '')
    await view.copyLink()
  }
  const direct = 'https://ns.chat.360.cn/zhaomi-so/client-up/demo/index.html'
  await view.restore({ ...report, share_link_type: 'direct', share_path: direct, share_hosting: 'nami' })
  assert.equal(view.shareUrl.value, direct)
  await view.restore({ ...report, share_link_type: 'short', share_path: 'https://report.zhaomi.cn/' })
  assert.equal(view.shareUrl.value, 'https://report.zhaomi.cn/')
  view.draft.title = 'New version'
  assert.equal(view.shareUrl.value, '')
})

test('historical verified uploads use their direct URL until edited', async () => {
  const view = dialog('admin')
  const path = '/s/Abcd1234efgh5678'
  await view.restore({ ...report, share_link_type: 'direct', share_hosting: 'nami',
    share_path: 'https://ns.chat.360.cn/zhaomi-so/client-up/demo/index.html', public_short_path: path })
  assert.equal(view.shareUrl.value, 'https://ns.chat.360.cn/zhaomi-so/client-up/demo/index.html')
  view.draft.content += 'new'
  assert.equal(view.shareUrl.value, '')
})

test('copy uses the verified official HTML URL even with both kinds of short link', async () => {
  const view = dialog('admin')
  const direct = 'https://ns.chat.360.cn/zhaomi-so/client-up/demo/index.html'
  await view.restore({ ...report, share_link_type: 'short', share_hosting: 'nami', share_path: 'https://report.zhaomi.cn/',
    public_short_path: '/s/Abcd1234efgh5678', verified_direct_url: direct })
  assert.equal(view.shareUrl.value, direct)
  await view.copyLink()
  assert.ok(view.calls.includes(direct))
})

test('Work file share is primary on publish and restore and can be copied while a manual is pending', async () => {
  const view = dialog('admin')
  const share = 'https://work.n.cn/sharefile/p0123456789abcdef0123'
  const row = { ...report, share_hosting: 'nami', share_link_type: 'work_share', share_path: share,
    verified_direct_url: 'https://ns.chat.360.cn/zhaomi-so/client-up/demo/index.html',
    public_short_path: '/s/Abcd1234efgh5678', manual_status: 'pending' }
  await view.restore(row)
  await view.publish()
  assert.equal(view.shareUrl.value, share)
  await view.copyShareUrl()
  await view.copyLink()
  assert.deepEqual(view.calls, ['publish', share])
  view.draft.content += 'edited'
  await view.copyShareUrl()
  assert.equal(view.shareUrl.value, '')
  assert.equal(view.calls.length, 2)
})

test('copy release content uses the rewritten edition and keeps the correct share link', async () => {
  const url = 'https://work.n.cn/sharefile/p0123456789abcdef0123'
  const published = { ...report, share_hosting: 'nami', share_link_type: 'work_share',
    share_path: url, project_html_path: '/d/Abcd1234efgh5678',
    content: '## 1.0 版本更新说明\n1. **导出筛选态**\n   仅导出所选月份。' }
  const view = dialog('guest', { digestShareText, getDigestReleaseCopy: async code => {
    assert.equal(code, 'Abcd1234efgh5678')
    return '• 可以按月份导出账单。\n• 账单会沿用筛选条件。'
  } })
  await view.restore(published)
  await view.copyLink()
  assert.deepEqual(view.calls, [[report.title, '• 可以按月份导出账单。\n• 账单会沿用筛选条件。', '在线说明 HTML：' + url].join('\n')])
  const fallback = dialog('guest', { digestShareText, getDigestReleaseCopy: async () => { throw Error('offline') } })
  await fallback.restore(published)
  await fallback.copyLink()
  assert.deepEqual(fallback.calls, [])
  let resolve
  const stale = dialog('admin', { digestShareText, getDigestReleaseCopy: () => new Promise(done => { resolve = done }) })
  await stale.restore(published)
  const copying = stale.copyLink()
  stale.draft.content += '修改'
  resolve('过期文案')
  await copying
  assert.deepEqual(stale.calls, [])
})

const savedRelease = {
  ...report, share_hosting: 'nami', share_link_type: 'work_share',
  share_path: 'https://work.n.cn/sharefile/p0123456789abcdef0123', project_html_path: '/d/Abcd1234efgh5678',
  manual_status: 'ready', manual_url: 'https://work.n.cn/sharefile/p123456789abcdef01234',
  content: '## 3.50.0 版本更新说明\n1. **任务搜索**\n   从搜索结果打开任务。',
}

test('legacy preview waits for compact highlights without showing or copying the detailed edition', async () => {
  let finish, started
  const ready = new Promise(resolve => { started = resolve })
  const view = dialog('admin', { digestShareText, getDigestReleaseCopy: () => {
    started()
    return new Promise(resolve => { finish = resolve })
  } })
  await view.restore(savedRelease)
  assert.equal(view.summaryVisible.value, false)
  const pending = view.publish()
  await ready
  assert.equal(view.summaryVisible.value, true)
  assert.equal(view.copying.value, true)
  assert.equal(view.summaryText.value, '')
  finish('• 输入关键词就能找到此前的任务。\n• 搜索结果可以直接打开。')
  await pending
  assert.equal(view.copying.value, false)
  assert.match(view.summaryText.value, /输入关键词就能找到此前的任务/)
  assert.ok(view.summaryText.value.includes(savedRelease.share_path))
  assert.ok(view.summaryText.value.includes(savedRelease.manual_url))
  assert.deepEqual(view.calls, ['publish'])
})

test('published highlights appear without a second rewrite and never advertise a pending manual', async () => {
  const view = dialog('admin', { digestShareText, getDigestReleaseCopy: async () => { throw Error('offline') } })
  await view.restore({ ...savedRelease, manual_status: 'failed', release_highlights:'• 可从搜索结果打开任务。\n• 可以查找历史任务。' })
  await view.publish()
  assert.equal(view.summaryVisible.value, true)
  assert.match(view.summaryText.value, /从搜索结果打开任务/)
  assert.ok(!view.summaryText.value.includes(savedRelease.manual_url))
  await view.copyLink()
  assert.deepEqual(view.calls, ['publish'])
})

test('dismissing the preview discards a late rewrite and a failed publication never opens it', async () => {
  let started, finish
  const ready = new Promise(resolve => { started = resolve })
  const view = dialog('admin', { digestShareText, getDigestReleaseCopy: (_code, signal) => {
    started(signal)
    return new Promise(resolve => { finish = resolve })
  } })
  await view.restore(savedRelease)
  const pending = view.publish()
  const signal = await ready
  view.closeSummary()
  assert.equal(signal.aborted, true)
  finish('已经关闭的文案')
  await pending
  assert.equal(view.summaryVisible.value, false)
  assert.ok(!view.summaryText.value.includes('已经关闭的文案'))
  const failed = dialog('admin', { publishTaskDigest: async () => { throw Error('publish failed') } })
  await failed.restore(savedRelease)
  await failed.publish()
  assert.equal(failed.summaryVisible.value, false)
})
