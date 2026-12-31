const { chromium } = require('../../tools/qalab-runner/eval/node_modules/playwright')
const assert = require('node:assert/strict')

async function checkDashboard() {
  const browser = await chromium.launch({ headless: true, executablePath: process.env.PLAYWRIGHT_TEST_EXECUTABLE })
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 980 } })
    await page.clock.setFixedTime(new Date('2026-12-03T08:00:00Z'))
    const base = process.env.UI_BASE_URL || 'http://127.0.0.1:5197'
    const errors = []
    page.on('pageerror', error => errors.push(error.message))
    const projects = [{ id: 1, name: '第一项目' }, { id: 2, name: '纳米 Work PC端' }]
    const task = { kind: 'task', id: 4, title: '登录回归', status: 'testing', note: '验证验证码', when: '2026-12-03T01:00:00Z' }
    const evaluation = { ...task, kind: 'eval', id: 7, title: '多轮测评', task_id: 3, batch_id: 'round', status: '进行中' }
    const release = { id: 5, project_id: 2, version: '2.4.0', release_date: '2026-12-03', content: '支持单点登录' }
    let fail = false
    await page.addInitScript(() => {
      localStorage.setItem('tp_token', 'test')
      localStorage.setItem('tp_last_project', '2')
    })
    await page.route(url => url.pathname.startsWith('/api/'), async route => {
      const url = new URL(route.request().url())
      let data = []
      if (url.pathname === '/api/auth/me') data = { user: { id: 1, name: '小王' }, memberships: projects.map(p => ({ project_id: p.id, role: 'member' })) }
      if (url.pathname === '/api/projects') data = projects
      if (url.pathname === '/api/stats/team-activity') {
        if (fail) return route.fulfill({ status: 503, json: { detail: 'test' } })
        data = url.searchParams.get('project_id') === '1' ? { members: [], releases: [], other_activity: { active: [{ ...task, id: 21, title: '待分配的任务', unassigned: true }], recent: [] } } : {
          members: [
            { user_id: 1, name: '小王', active: [task, evaluation, { ...task, id: 8, title: '兼容性验证', status: 'blocked' }], recent: [{ ...evaluation, id: 9, task_id: null, batch_id: null, status: '执行完成', title: '历史单条测评' }] },
            ...['晓林', '陈晨', '周宁', '李明'].map((name, index) => ({
              user_id: index + 2, name,
              active: Array.from({ length: 6 - index }, (_, n) => n === 0 ? task : {
                ...(n % 2 === 0 ? evaluation : task), id: 100 + index * 10 + n,
                title: ['登录态验证', '历史记录回归', '附件解析测评', '客户端兼容性验证', '多轮上下文测评', '任务恢复验证'][n],
              }),
              recent: Array.from({ length: [7, 4, 6, 2][index] }, (_, n) => ({
                ...(n % 3 === 0 ? evaluation : task), id: 200 + index * 10 + n,
                when: new Date(Date.UTC(2026, 11, 3 - (index + n * 2) % 7, 2)).toISOString(),
              })),
            })),
          ],
          releases: [release, { ...release, id: 6, version: '2.3.2', release_date: '2026-12-01', content: '优化多轮对话记录展示' },
            { ...release, id: 7, version: '2.3.1', release_date: '2026-11-28', content: '更新文件上传与预览' }],
        }
      }
      if (url.pathname === '/api/eval-judge/dimension-stats') data = { dims: [], judged_total: 0, overall_rate: 0 }
      if (url.pathname === '/api/eval-queue/history' && url.searchParams.get('run_id') === '9') {
        data = [{ run_id: 9, status: 'done', payload: { title: '历史单条测评' } }]
      }
      if (url.pathname === '/api/releases') data = { items: [release], total: 1 }
      if (url.pathname === '/api/releases/5') data = release
      if (url.pathname === '/api/tasks') data = [{ ...task, project_id: 2, assigned_to: 1, priority: 'p2' }]
      if (url.pathname.endsWith('/digests/generate')) data = { title: '测试日报', content: '登录回归' }
      return route.fulfill({ json: { code: 0, data } })
    })
    await page.goto(base + '/dashboard')
    const main = page.getByRole('main')
    await main.getByRole('link', { name: '登录回归' }).waitFor()
    assert.equal(await main.locator('.ring strong').innerText(), '10')
    assert.equal(await main.locator('.trend .sum').innerText(), '11')
    const evalZone = main.locator('.eval-zone')
    await evalZone.getByRole('heading', { name: '对话测评专区' }).waitFor()
    assert.equal(await evalZone.getByRole('button', { name: /进行中 7/ }).count(), 1)
    assert.equal(await evalZone.getByRole('button', { name: /近 7 天完成 9/ }).count(), 1)
    const personalWork = main.getByRole('button', { name: '查看小王的工作' })
    assert.doesNotMatch(await main.locator('.roster').innerText(), /对话测评/)
    assert.equal(await personalWork.locator('b').innerText(), '2')
    assert.equal(await personalWork.locator('.track').getAttribute('title'), '功能测试：正在做 2 项，近 7 天完成 0 项')
    assert.equal(await personalWork.locator('.track .active').evaluate(el => el.style.width), '25%')
    assert.equal(await personalWork.locator('.track .done').evaluate(el => el.style.width), '0%')
    await main.getByRole('button', { name: '查看晓林的工作' }).click()
    await main.getByRole('button', { name: '最近完成 4' }).click()
    await personalWork.click()
    const badgeOf = (container, title) => container.locator('li').filter({ has: page.getByRole('link', { name: title, exact: true }) }).locator('.kind-badge')
    assert.equal(await badgeOf(main.locator('.stream'), '登录回归').innerText(), '功能测试')
    assert.equal(await main.locator('.stream').getByRole('link', { name: '多轮测评', exact: true }).count(), 0)
    assert.equal(await badgeOf(evalZone, '多轮测评').innerText(), '对话测评')
    if (process.env.BOARD_PREVIEW_PATH) await page.screenshot({ path: process.env.BOARD_PREVIEW_PATH })
    await main.getByRole('button', { name: '查看陈晨的工作' }).click()
    await main.getByRole('heading', { name: '陈晨的工作动态' }).waitFor()
    await main.getByRole('button', { name: '查看小王的工作' }).click()
    await main.getByRole('button', { name: '阻塞 1' }).click()
    await page.getByRole('dialog').getByRole('link', { name: '兼容性验证' }).waitFor()
    assert.equal(await badgeOf(page.getByRole('dialog'), '兼容性验证').innerText(), '功能测试')
    await page.keyboard.press('Escape')
    await main.getByRole('button', { name: /功能测试 [1-9] 项/ }).first().click()
    await page.getByRole('dialog').locator('li').first().waitFor()
    assert.equal(await page.getByRole('dialog').locator('.kind-badge.eval').count(), 0)
    await page.keyboard.press('Escape')
    await main.getByRole('link', { name: '兼容性验证' }).waitFor()
    assert.equal(await main.getByRole('link', { name: '多轮测评' }).getAttribute('href'), '/eval-tasks?project_id=2&task_id=3&batch_id=round')
    await main.getByRole('link', { name: '登录回归' }).click()
    await page.getByRole('dialog').waitFor()
    await page.goBack()
    await evalZone.getByRole('button', { name: /近 7 天完成 9/ }).click()
    await page.getByRole('dialog').getByRole('link', { name: '历史单条测评' }).click()
    await page.getByRole('dialog').getByRole('heading', { name: '历史单条测评' }).waitFor()
    await page.goBack()
    await main.getByRole('link', { name: '任务日报' }).click()
    await page.getByRole('dialog', { name: '编写任务日报' }).waitFor()
    await page.goBack()
    await main.getByRole('link', { name: '2.4.0' }).click()
    await page.getByRole('dialog', { name: '发版详情 · 2.4.0' }).waitFor()
    await page.goBack()
    await page.setViewportSize({ width: 390, height: 844 })
    await main.getByRole('heading', { name: '近 7 天完成趋势' }).waitFor()
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false)
    await main.getByRole('combobox', { name: '当前项目' }).click()
    await page.getByRole('option', { name: '第一项目' }).click()
    await main.getByText('当前项目暂无已启用成员').waitFor()
    assert.equal(await main.getByText('登录回归', { exact: true }).count(), 0)
    assert.equal(await main.locator('.roster .person').count(), 0)
    assert.equal(await main.locator('.ring strong').innerText(), '1')
    await main.getByRole('button', { name: '待分配 1' }).click()
    await page.getByRole('dialog').getByRole('link', { name: '待分配的任务' }).waitFor()
    await page.keyboard.press('Escape')
    fail = true
    await main.getByRole('button', { name: '刷新' }).click()
    await main.getByText('团队工作动态加载失败').waitFor()
    fail = false
    await main.getByRole('button', { name: '重试' }).click()
    await main.getByText('当前项目暂无已启用成员').waitFor()
    assert.deepEqual(errors, [])
    console.log('PASS team dashboard navigation, project switch, retry and mobile')
  } finally {
    await browser.close()
  }
}
checkDashboard().catch(error => { console.error(error); process.exitCode = 1 })
