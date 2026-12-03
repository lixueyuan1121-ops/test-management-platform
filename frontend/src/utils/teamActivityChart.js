const dayMs = 86400000
const beijingOffset = 8 * 3600000
const dateKey = milliseconds => new Date(milliseconds + beijingOffset).toISOString().slice(0, 10)

export function summarizeActivity(board, now = Date.now()) {
  const members = board?.members || []
  const active = new Map(), recent = new Map()
  const sources = board?.other_activity ? [...members, board.other_activity] : members
  for (const member of sources) {
    for (const item of member.active) active.set(item.kind + item.id, item)
    for (const item of member.recent) recent.set(item.kind + item.id, item)
  }
  const days = Array.from({ length: 7 }, (_, index) => {
    const key = dateKey(now - (6 - index) * dayMs)
    return { key, label: key.slice(5).replace('-', '/'), task: 0, eval: 0, items: [] }
  })
  for (const item of recent.values()) {
    const stamp = Date.parse(item.when)
    if (!Number.isFinite(stamp)) continue
    const day = days.find(day => day.key === dateKey(stamp))
    if (day) {
      day[item.kind]++
      day.items.push(item)
    }
  }
  const current = [...active.values()]
  const blocked = current.filter(item => item.kind === 'task' && item.status === 'blocked')
  const unassigned = board?.other_activity?.active.filter(item => item.unassigned) ?? members.find(m => m.user_id == null)?.active ?? []
  const peak = Math.max(2, ...days.map(day => day.items.length))
  return {
    days, active: current, blocked, unassigned,
    tasks: current.filter(item => item.kind === 'task').length,
    recent: days.reduce((total, day) => total + day.items.length, 0),
    ceiling: Math.ceil(peak / 2) * 2,
    people: members.filter(m => m.user_id != null).length,
  }
}
