import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { runInNewContext } from 'node:vm'
import { test } from 'node:test'

// Execute the actual view handlers with an API boundary double, without a browser.
const source = readFileSync(new URL('../src/views/Tasks.vue', import.meta.url), 'utf8')
const openEdit = source.slice(source.indexOf('function openEdit(row)'), source.indexOf('// ---- 任务详情'))
const submit = source.slice(source.indexOf('async function submit()'), source.indexOf('async function changeStatus('))
function editor() {
  const ctx = {
    form: {}, dialog: {}, LEDGER_DEFAULTS: { conclusion: '' }, pid: { value: 1 }, isApp: { value: false },
    ElMessage: { success() {}, warning() {} }, load: async () => {},
    updateTask: async (id, payload) => { ctx.saved = payload; return {} },
  }
  runInNewContext(`${openEdit}\n${submit}`, ctx)
  ctx.openEdit({ id: 1, title: '首次访问推荐弹窗', status: 'pending', assigned_to: 1, assigned_date: '2026-11-04' })
  return ctx
}

test('saving notes from an older editor does not resend the old task status', async () => {
  const ctx = editor()
  ctx.form.conclusion = '已上预发，等待素材'
  await ctx.submit()
  assert.equal(ctx.saved.conclusion, '已上预发，等待素材')
  assert.equal(Object.hasOwn(ctx.saved, 'status'), false)
})

test('an intentional status edit includes the original status for conflict detection', async () => {
  const ctx = editor()
  ctx.form.status = 'ready_online'
  await ctx.submit()
  assert.equal(ctx.saved.status, 'ready_online')
  assert.equal(ctx.saved.expected_status, 'pending')
})

test('editing a task keeps, replaces or clears its local requirement independently of the URL', async () => {
  const ctx = editor()
  const url = 'https://example.org/spec'
  const row = { ...ctx.form, id: 2, requirement_url: url, requirement_file_name: '原需求.pdf' }
  ctx.dialog.requirementFile = { name: '上次未保存.md' }
  ctx.openEdit(row)
  assert.equal(ctx.dialog.savedRequirementName, row.requirement_file_name)
  await ctx.submit()
  assert.equal(Object.hasOwn(ctx.saved, 'requirement_file'), false)

  ctx.readRequirementFile = async file => ({ name: file.name, content_base64: 'YQ==' })
  ctx.dialog.requirementFile = { name: '新版.md' }
  await ctx.submit()
  assert.equal(ctx.saved.requirement_file.name, '新版.md')
  assert.equal(ctx.saved.requirement_url, url)

  ctx.dialog.requirementFile = null
  await ctx.submit()
  assert.equal(ctx.saved.requirement_file, null)
  assert.equal(ctx.saved.requirement_url, url)
})
