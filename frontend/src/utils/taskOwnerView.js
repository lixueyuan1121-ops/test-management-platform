import { hasRisk, taskAssigneeOptions } from './taskLedger.js'

export const loadSegments = [
  { key: 'working', label: '测试 / 回归', color: '#4984ea' },
  { key: 'pending', label: '待跟进', color: '#92a9c6' },
  { key: 'waiting', label: '待修复 / 暂停', color: '#e9a43f' },
  { key: 'risk', label: '风险 / 阻塞', color: '#de5c61' },
]

function stage(row) {
  if (row.status === 'closed') return 'closed'
  if (['ready_online', 'online'].includes(row.status)) return 'done'
  if (hasRisk(row)) return 'risk'
  if (['testing', 'regressing'].includes(row.status)) return 'working'
  if (['waiting_fix', 'paused'].includes(row.status)) return 'waiting'
  return 'pending'
}

function group(id, name, member = null) {
  return { id, name, member, rows: [], open: 0, done: 0, closed: 0, working: 0, pending: 0, waiting: 0, risk: 0 }
}

function add(target, row, key) {
  target.rows.push(row)
  target[key]++
  if (key !== 'done' && key !== 'closed') target.open++
}

// 输入为当前项目已筛选的任务。多人任务按负责人分别计数，全局仍按原始任务计数。
export function ownerWorkload(rows, members, ownerFilter = []) {
  const selected = new Set(ownerFilter)
  const team = new Map()
  for (const m of taskAssigneeOptions(members, true)) {
    if (!selected.size || selected.has(m.user_id)) {
      team.set(m.user_id, group(m.user_id, m.name || m.username, m))
    }
  }
  const unassigned = group('__unset', '待分配')
  const other = group('other', '其他负责人')
  let open = 0
  for (const row of rows) {
    const ids = new Set(row.assigned_to_ids || [])
    if (row.assigned_to != null) ids.add(row.assigned_to)
    const key = stage(row)
    if (key !== 'done' && key !== 'closed') open++
    if (!ids.size) {
      add(unassigned, row, key)
      continue
    }
    let matched = false
    for (const id of ids) {
      if (!team.has(id)) continue
      add(team.get(id), row, key)
      matched = true
    }
    // 仅有访客、停用或已离开项目的负责人时，保留任务供管理员重新指派。
    if (!matched) add(other, row, key)
  }
  const people = [...team.values()].sort((a, b) =>
    a.open - b.open || a.name.localeCompare(b.name, 'zh-CN') || a.id - b.id)
  return {
    people, open, other,
    unassigned: !selected.size || selected.has('__unset') ? unassigned : null,
    peak: Math.max(1, people.at(-1)?.open || 0),
  }
}

export function ownerTaskRows(rows, tab) {
  const rank = { risk: 0, working: 1, pending: 1, waiting: 1, done: 2, closed: 3 }
  return rows.filter(row => {
    if (tab === 'all') return true
    const key = stage(row)
    return tab === 'open' ? rank[key] < 2 : tab === key
  }).sort((a, b) => rank[stage(a)] - rank[stage(b)] ||
    (a.priority || 'p2').localeCompare(b.priority || 'p2') ||
    (a.expected_completion || '9999').localeCompare(b.expected_completion || '9999'))
}
