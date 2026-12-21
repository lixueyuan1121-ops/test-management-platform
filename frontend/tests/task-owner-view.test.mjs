import { test } from 'node:test'
import assert from 'node:assert/strict'
import { ownerTaskRows, ownerWorkload } from '../src/utils/taskOwnerView.js'
import { filterLedger } from '../src/utils/taskLedger.js'

const members = ['member','member','admin','guest','member'].map((role, i) => ({
  user_id: i+1, name: '成员' + (i+1), role, user_status: i === 4 ? 'disabled' : 'active',
}))
const rows = [
  { id: 1, status: 'testing', assigned_to: 1, assigned_to_ids: [1, 2, 2] },
  { id: 2, status: 'waiting_fix', assigned_to: 1 },
  { id: 3, status: 'blocked', assigned_to: 1 },
  { id: 4, status: 'ready_online', assigned_to: 1 },
  { id: 5, status: 'online', assigned_to: 1, risk_level: 'red' },
  { id: 6, status: 'closed', assigned_to: 1 },
  { id: 7, status: 'pending', assigned_to_ids: [] },
  { id: 8, status: 'unassigned', assigned_to: null },
  { id: 9, status: 'testing', assigned_to_ids: [5, 4, 9] },
]

test('有效成员含零任务，未完成升序，多人任务只在各人名下计一次', () => {
  const result = ownerWorkload(rows, members)
  assert.deepEqual(result.people.map(p => [p.id, p.open, p.rows.length]), [[3,0,0],[2,1,1],[1,3,6]])
  assert.equal(result.peak, 3)
  assert.equal(result.open, 6)
  assert.deepEqual(result.unassigned.rows.map(t => t.id), [7,8])
  assert.deepEqual(result.other.rows.map(t => t.id), [9])
  const p = result.people.at(-1)
  assert.deepEqual([p.working,p.waiting,p.risk,p.done,p.closed], [1,1,1,2,1])
  assert.deepEqual(ownerTaskRows(p.rows,'open').map(r => r.id), [3,1,2])
  assert.deepEqual(ownerTaskRows(p.rows,'done').map(r => r.id), [4,5])
  assert.deepEqual(ownerTaskRows(p.rows,'closed').map(r => r.id), [6])
  assert.deepEqual(ownerTaskRows(p.rows,'all').map(r => r.id), [3,1,2,4,5,6])
  assert.equal(p.rows[0].id, 1)
})

test('负责人筛选与列表联动，不带出共同负责人；待分配可单独筛选', () => {
  for (const owner of [[2], ['__unset'], [2, '__unset']]) {
    const filters = { keyword:'', status:[], owner, priority:[], version:[], risk:'', impact:'', riskOnly:false }
    const view = ownerWorkload(filterLedger(rows,filters), members, owner)
    assert.deepEqual(view.people.map(p => p.id), owner.filter(Number.isInteger))
    assert.equal(view.unassigned?.rows.length || 0, owner.includes('__unset') ? 2 : 0)
    assert.equal(view.other.rows.length, 0)
  }
})

test('风险覆盖进行中分类，测试完成和关闭退出负荷，空项目不生成假数据', () => {
  const tasks = ['regressing','paused','at_risk','pending','testing'].map((status,i) =>
    ({ id:i, status, assigned_to: 1, affects_release:i === 4 }))
  const p = ownerWorkload(tasks,members).people.at(-1)
  assert.deepEqual([p.open,p.working,p.waiting,p.risk,p.pending], [5,1,1,2,1])
  assert.equal(ownerWorkload([],[]).people.length, 0)
  assert.equal(ownerWorkload([],members).people.length, 3)
})
