export const TASK_STATUS = {
  unassigned: { label: '待分配', type: 'info' },
  pending: { label: '待跟进', type: 'info' },
  testing: { label: '测试中', type: 'warning' },
  waiting_fix: { label: '待开发修复', type: 'warning' },
  regressing: { label: '回归中', type: 'primary' },
  at_risk: { label: '有风险', type: 'danger' },
  paused: { label: '暂停', type: 'info' },
  ready_online: { label: '测试完成', type: 'primary' },
  blocked: { label: '阻塞', type: 'danger' },
  online: { label: '已上线', type: 'success' },
  closed: { label: '已关闭', type: 'info' },
}
export const RISK_META = {
  red: { label: '红 · 高风险', type: 'danger' },
  yellow: { label: '黄 · 需关注', type: 'warning' },
  green: { label: '绿 · 正常', type: 'success' },
}
export const LEDGER_DEFAULTS = {
  risk_level: null, target_version: '', progress_note: '',
  expected_completion: null, next_action: '', action_owner: '', feedback_due_at: null,
  affects_release: null, conclusion: '',
}
export const localDate = () => {
  const d = new Date()
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
}
// A one-day selection is the daily follow-up view, including unfinished carryovers.
// Wider ranges deliberately filter by assignment date.
export function taskDateQuery(range, versions = []) {
  // Version selection covers the complete version, including historical completed tasks.
  if (versions.length) return {}
  if (!Array.isArray(range) || range.length !== 2 || !range[0] || !range[1]) return {}
  return range[0] === range[1]
    ? { date: range[0] }
    : { start_date: range[0], end_date: range[1] }
}
export const taskOwners = row => row.assigned_to_name || '待分配'
export const taskAssigneeOptions = (members, ingested = false) => members.filter(m =>
  m.user_status === 'active' && (!ingested || m.role !== 'guest'))
export function taskAssigneeLabel(members, userId, fallback) {
  const member = members.find(m => m.user_id === userId)
  return member ? `${member.name} (${member.username})${member.user_status === 'disabled' ? '（已停用）' : ''}` : fallback
}
export const hasRisk = row => ['red', 'yellow'].includes(row.risk_level) || ['blocked', 'at_risk'].includes(row.status) || row.affects_release === true
export function filterLedger(tasks, filters) {
  const keyword = filters.keyword.trim().toLocaleLowerCase()
  return tasks.filter(row =>
    [row.title, row.description, row.assigned_to_name, row.developer, row.progress_note, row.next_action, row.action_owner]
      .filter(Boolean).join(' ').toLocaleLowerCase().includes(keyword) &&
    (!filters.status.length || filters.status.includes(row.status)) &&
    (!filters.owner.length || filters.owner.some(id => id === '__unset' ? !row.assigned_to_ids?.length && row.assigned_to == null : (row.assigned_to_ids || [row.assigned_to]).includes(id))) &&
    (!filters.priority.length || filters.priority.includes(row.priority)) &&
    (!filters.version.length || filters.version.some(version => version === '__unset' ? !row.target_version : row.target_version === version)) &&
    (!filters.risk || (filters.risk === '__unset' ? !row.risk_level : row.risk_level === filters.risk)) &&
    (filters.impact === '' || (filters.impact === '__unset' ? row.affects_release == null : row.affects_release === (filters.impact === 'yes'))) &&
    (!filters.riskOnly || hasRisk(row)))
}
export function downloadText(content, filename, type = 'text/plain;charset=utf-8') {
  const url = URL.createObjectURL(new Blob([content], { type }))
  const link = document.createElement('a')
  link.href = url
  link.download = filename.replace(/[\\/:*?"<>|]/g, '_')
  link.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

// Use the author's saved explanations whenever a rewritten edition is unavailable.
export function digestShareText(draft, onlineUrl, releaseBody) {
  const lines = [draft.title.trim()]
  if (releaseBody != null) {
    if (releaseBody) lines.push(releaseBody)
  } else {
    let release = false, inItem = false
    for (const raw of (draft.content || '').split(/\r?\n/)) {
      const line = raw.trim().replace(/\*\*/g, '')
      if (/^##\s/.test(raw)) {
        const heading = line.slice(2).trim()
        release = heading.endsWith('版本更新说明')
        inItem = false
        if (release && !draft.title.endsWith(heading)) lines.push(heading)
      } else if (release && /^#{3,}\s/.test(raw)) {
        inItem = false
        const section = line.replace(/^#+\s*/, '')
        if (section !== '更新内容') lines.push(section)
      } else if (release && /^\d+[.、]\s*\S/.test(raw)) {
        inItem = true
        lines.push(line)
      } else if (inItem && line && !/^标签[：:]/.test(line)) {
        lines.push('   ' + line)
      }
    }
  }
  lines.push(`在线说明 HTML：${onlineUrl}`)
  if (!draft.public_short_path && draft.verified_direct_url && draft.verified_direct_url !== onlineUrl) lines.push(`备用 HTML 直链：${draft.verified_direct_url}`)
  if (draft.manual_url) lines.push(`使用说明和相关案例详见：${draft.manual_url}`)
  return lines.join('\n')
}
