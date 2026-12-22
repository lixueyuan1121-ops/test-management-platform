// 使用编译产物和模拟接口运行，不依赖真实项目或账号。
const { chromium } = require('../../tools/qalab-runner/eval/node_modules/playwright')
const assert = require('node:assert/strict')
const path = require('node:path')

;(async () => {
  const browser = await chromium.launch({ executablePath: process.env.PLAYWRIGHT_TEST_EXECUTABLE })
  const page = await browser.newPage({ viewport: { width: 1440, height: 960 } })
  const errors = []
  const members = ['周予安','徐景','郑明','方舒','张然','陈雪','吴楠','林可','测试访客','停用成员'].map((name,i) =>
    ({ user_id: i+1, name, username: 'user'+i, user_status: i===9?'disabled':'active', role: i===8?'guest':'member' }))
  const rows = []
  function task(title, status, ids, extra = {}) {
    rows.push({ id:rows.length+1, project_id:1, assigned_date:'2026-12-18', is_carried:true, priority:'p2', title, status, target_version:'3.48.0',
      assigned_to:ids[0] ?? null, assigned_to_ids:ids, assigned_to_name:ids.map(id => members[id-1].name).join('、'), ...extra })
  }
  task('对话页附件上传与断点续传','testing',[2,3],{ progress_note:'大文件上传场景已验证，正在测试弱网重试。', expected_completion:'2026-12-23' })
  task('多窗口切换后会话状态同步','ready_online',[2])
  task('首次启动引导流程优化','online',[2])
  task('搜索历史记录清理','pending',[])
  task('小窗模式支持拖动调整大小','unassigned',[])
  task('本地文档打开兼容性验证','blocked',[3],{ progress_note:'等待开发处理预览异常',priority:'p0' })
  task('应用更新提示','pending',[10])
  for (let id=4;id<=8;id++) {
    for (const state of ['testing','waiting_fix','pending','testing','regressing','blocked','paused'].slice(0,id-1)) task('测试场景 '+rows.length,state,[id])
  }
  let platformAdmin = true, assigned, detailAttempts = 0
  const btn = (node,name) => node.getByRole('button',{ name, exact:true })
  page.on('pageerror', e => errors.push(e.message))
  page.setDefaultTimeout(4500)
  try {
    await page.addInitScript(() => localStorage.setItem('tp_token','test'))
    await page.route('**/*', async route => {
      const req = route.request(), url = new URL(req.url()), key = url.pathname
      if (url.origin !== 'http://localhost:5194') return route.abort()
      if (!key.startsWith('/api/')) {
        if (!/^\/assets\/[\w.-]+$/.test(key) && key !== '/tasks') return route.fulfill({ status:204 })
        return route.fulfill({ path:path.join(__dirname,'../dist',key === '/tasks' ? 'index.html' : key) })
      }
      let data = []
      if (key==='/api/auth/me') data={ user:{ id:1, name:'周予安' }, is_platform_admin:platformAdmin, memberships:[{project_id:1,role:'admin'}] }
      if (key==='/api/projects') data=[{id:1,name:'演示项目 PC端'},{id:2,name:'演示项目 APP端',platform_type:'app'}]
      if (key==='/api/projects/1/members') data=members
      if (key==='/api/projects/2/members') data=[{ ...members[0], user_id:20, name:'新项目成员' }]
      if (key==='/api/tasks/6') {
        if (!detailAttempts++) return route.fulfill({status:503,json:{code:503,msg:'重试'}})
        data = { ...rows.find(r => r.id === 6), history: [
          { time:'2026-12-18T08:12:04+08:00', kind:'created', source:'legacy' },
          { time:'2026-12-18T10:11:46+08:00', kind:'change', source:'manual',
            actor:'郑明', from_status:'testing', to_status:'blocked' },
        ] }
      }
      if (key==='/api/tasks/checklist-summary') data={1:{passed:6,total:10}}
      if (key==='/api/tasks' && req.method()==='POST') {
        assigned=req.postDataJSON()
        task(assigned.title,'pending',assigned.assigned_to_ids)
        data=rows.at(-1)
      } else if (key==='/api/tasks' && url.searchParams.get('project_id')==='1') data=rows
      await route.fulfill({ json:{code:0,data} })
    })
    await page.goto('http://localhost:5194/tasks?project_id=1')
    await btn(page,'负责人视图').click()
    const people=page.locator('.owner-view .person')
    await people.first().waitFor()
    assert.equal(await people.count(),8)
    assert.match(await people.first().innerText(),/周予安/)
    await btn(page,'给徐景派任务').waitFor()
    await page.getByText('验收通过 6/10').waitFor()
    assert.equal(await page.locator('.progress strong').innerText(),'67%')
    await page.evaluate(() => document.fonts.ready)
    if (process.env.OWNER_SCREENSHOT) await page.screenshot({ path:process.env.OWNER_SCREENSHOT, animations:'disabled' })
    await page.locator('.tasks-pane nav button').nth(1).click()
    assert.equal(await page.locator('.tasks-pane article').count(),1)
    await page.locator('.tasks-pane nav button').nth(2).click()
    assert.equal(await page.locator('.tasks-pane article').count(),2)
    await people.nth(2).click()
    assert.match(await page.locator('.tasks-pane article').first().innerText(),/等待开发处理/)
    await page.locator('.task-link').first().click()
    const dialog = page.getByRole('dialog')
    await dialog.getByText('任务详情',{exact:true}).waitFor()
    await btn(dialog,'重试').click()
    const history = dialog.getByRole('region',{name:'任务变更记录'})
    await history.getByText(/早期记录不完整/).waitFor()
    assert.deepEqual(await history.locator('time').allTextContents(), ['2026-12-18 10:11:46','2026-12-18 08:12:04'])
    assert.match(await history.innerText(), /测试中\s*→\s*阻塞/)
    assert.equal(detailAttempts,2)
    await page.keyboard.press('Escape')
    await dialog.waitFor({state:'hidden'})
    await page.locator('.queue').first().click()
    assert.equal(await page.locator('.tasks-pane article').count(),2)
    await btn(page,'分配').first().click()
    await dialog.getByText('编辑任务',{exact:true}).waitFor()
    await btn(dialog,'取消').click()
    await people.first().click()
    await btn(page,'给周予安派任务').click()
    await dialog.locator('textarea').first().fill('新分配的任务')
    await btn(dialog,'保存').click()
    await page.locator('.task-link').filter({hasText:'新分配的任务'}).waitFor()
    assert.deepEqual(assigned.assigned_to_ids,[1])
    assert.equal(assigned.project_id,1)
    await btn(page,'任务列表').click()
    await page.locator('tr').filter({hasText:'新分配的任务'}).first().waitFor()
    await btn(page,'负责人视图').click()
    await page.locator('.workspace-actions .el-select').first().click()
    await page.getByRole('option',{name:'演示项目 APP端'}).click()
    await btn(page,'给新项目成员派任务').waitFor()
    assert.equal(await people.count(),1)
    assert.equal(await page.locator('.task-link').count(),0)
    platformAdmin=false
    await page.reload()
    await btn(page,'新建任务').waitFor()
    assert.equal(await btn(page,'负责人视图').count(),0)
    assert.deepEqual(errors,[])
    console.log('负责人视图权限、排序、详情、待分配、派单、列表及项目切换通过')
  } finally { await browser.close() }
})().catch(error => { console.error(error); process.exitCode=1 })
