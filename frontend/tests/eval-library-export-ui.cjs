// Run against the local frontend with mocked APIs. Check the actual downloaded bytes.
const { chromium } = require('../../tools/qalab-runner/eval/node_modules/playwright')
const assert = require('node:assert/strict')
const fs = require('node:fs/promises')
const { execFileSync } = require('node:child_process')

;(async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH })
  try {
    const page = await browser.newPage()
    page.setDefaultTimeout(10000)
    const prompt = '阅读 {{资料}}\n\n~~~markdown\n# 保留原文\n~~~'
    const rows = [
      { id: 21, title: '第一问', conversation_group: '选题', turn_index: 0, prompt,
        attachments: [{ name: '资料.pdf', url: 'https://example.com/data.pdf' }], dialog_options: { model: 'demo' } },
      { id: 22, title: '追问', conversation_group: '选题', turn_index: 1, prompt: '继续展开', expected: '沿用上一轮',
        verification_rules: [{ kind: 'file_readable', file_pattern: '*.pdf' }] },
      { id: 23, title: '无需导出', prompt: '未勾选的提问' },
    ]
    await page.addInitScript(() => localStorage.setItem('tp_token', 'local-test'))
    const requested = []
    let failExport = false
    await page.route('**/api/**', async route => {
      const path = new URL(route.request().url()).pathname
      if (path.endsWith('/eval-queries/export')) {
        const { project_id, query_ids } = route.request().postDataJSON()
        requested.push([project_id, query_ids])
        if (failExport) return route.fulfill({ status: 422, json: { code: 422, msg: '附件「资料.pdf」下载失败' } })
        if (process.env.EXPORT_API_BASE_URL) {
          const response = await route.fetch({ url: process.env.EXPORT_API_BASE_URL + path })
          return route.fulfill({ response })
        }
        // Fixture for checking the browser's response handling without a backend.
        const zip = query_ids.includes(21)
        return route.fulfill({ headers: {
          'Content-Type': zip ? 'application/zip' : 'text/markdown',
          'Content-Disposition': 'attachment; filename*=UTF-8' + "''" + encodeURIComponent('演示项目-对话测评用例-测试.' + (zip ? 'zip' : 'md')),
        }, body: zip ? Buffer.from('504b0506' + '00'.repeat(18), 'hex') : '## 用例 22 · 追问' })
      }
      let data = []
      if (path.endsWith('/auth/me')) data = { user: { id: 1, name: '只读成员' }, memberships: [{ project_id: 1, role: 'guest' }] }
      if (path.endsWith('/projects')) data = [{ id: 1, name: '演示项目' }]
      if (path.endsWith('/ai/eval-queries')) data = rows.map(row => ({ ...row, ai_task_id: 7, project_id: 1 }))
      await route.fulfill({ json: { code: 0, data } })
    })
    await page.goto((process.env.UI_BASE_URL || 'http://127.0.0.1:5198') + '/eval-library')
    const button = page.getByRole('button', { name: /导出 (Markdown|ZIP)/ })
    const check = title => page.locator('tbody tr').filter({ has: page.getByRole('button', { name: title, exact: true }) }).locator('.el-checkbox')
    await check('追问').waitFor()
    assert.equal(await button.isDisabled(), true)
    await check('追问').click()
    await check('第一问').click()
    const waiting = page.waitForEvent('download')
    await button.click()
    const download = await waiting
    assert.match(download.suggestedFilename(), /^演示项目-对话测评用例-.*\.zip$/)
    const zipPath = await download.path()
    assert.equal((await fs.readFile(zipPath)).subarray(0, 2).toString(), 'PK')
    if (process.env.EXPORT_API_BASE_URL) {
      const md = execFileSync('python3', ['-c',
        "import sys,zipfile; z=zipfile.ZipFile(sys.argv[1]); assert z.testzip() is None; assert z.read('attachments/21/1/资料.pdf') == b'PDF-fixture'; sys.stdout.buffer.write(z.read('对话测评用例.md'))",
        zipPath], { encoding: 'utf8' })
      assert.ok(md.indexOf('## 用例 21') >= 0 && md.indexOf('## 用例 22') > md.indexOf('## 用例 21'))
      for (const value of ['~~~~text\n' + prompt + '\n~~~~', '轮次（从 0 开始）：1', '沿用上一轮', 'attachments/21/1/资料.pdf', 'file_readable', '"model": "demo"']) assert.ok(md.includes(value), value)
      assert.ok(!md.includes('未勾选的提问'))
    }
    failExport = true
    await button.click()
    await page.getByText('附件「资料.pdf」下载失败', { exact: true }).waitFor()
    failExport = false
    await check('第一问').click()
    const next = page.waitForEvent('download')
    await button.click()
    const plain = await next
    assert.match(plain.suggestedFilename(), /\.md$/)
    const partial = await fs.readFile(await plain.path(), 'utf8')
    assert.match(partial, /## 用例 22/)
    assert.ok(!partial.includes('## 用例 21'))
    await check('追问').click()
    assert.equal(await button.isDisabled(), true)
    assert.deepEqual(requested, [[1, [21, 22]], [1, [21, 22]], [1, [22]]])
    console.log('PASS: ZIP and Markdown downloads, selected IDs, error handling and retry')
  } finally { await browser.close() }
})().catch(error => { console.error(error); process.exitCode = 1 })
