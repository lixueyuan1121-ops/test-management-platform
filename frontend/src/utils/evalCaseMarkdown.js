// Keep prompts literal, including Markdown examples, placeholders and blank lines.
function block(value, language = 'text') {
  const text = String(value ?? '')
  let length = 3
  for (const match of text.matchAll(/~{3,}/g)) length = Math.max(length, match[0].length + 1)
  const fence = '~'.repeat(length)
  return fence + language + '\n' + text + '\n' + fence
}

function label(value) {
  return String(value ?? '').replace(/\s+/g, ' ').trim().replace(/[\\*_[\]<>#\x60]/g, '\\$&')
}

export function evalCasesMarkdown(rows, projectName) {
  const lines = ['# ' + label(projectName) + ' · 对话测评用例', '',
    '每条用例只发送「提问」中的内容。「预期结果」和「产物检查」用于回答后的判定。']
  const sessions = new Map()
  for (const row of rows) {
    const group = row.conversation_group?.trim()
    const key = group ? JSON.stringify([row.ai_task_id ?? null, group]) : row.id
    if (!sessions.has(key)) sessions.set(key, [])
    sessions.get(key).push(row)
  }
  for (const cases of sessions.values()) {
    cases.sort((a, b) => (a.turn_index ?? 0) - (b.turn_index ?? 0))
    const grouped = Boolean(cases[0].conversation_group?.trim()) && cases.some(row => (row.turn_index ?? 0) > 0)
    for (const row of cases) {
      lines.push('', '## 用例 ' + row.id + ' · ' + label(row.title), '')
      if (row.dimension) lines.push('- 维度：' + label(row.dimension))
      if (row.conversation_group) {
        lines.push('- 对话组：' + label(row.conversation_group), '- 轮次（从 0 开始）：' + (row.turn_index ?? 0))
      }
      if (grouped && row.ai_task_id != null) lines.push('- 来源批次：' + row.ai_task_id)
      lines.push(grouped ? '- 同批次同组的用例按轮次在同一会话内执行' : '- 单独开启会话')
      if (row.dialog_options && Object.keys(row.dialog_options).length) {
        lines.push('', '### 对话配置', '', block(JSON.stringify(row.dialog_options, null, 2), 'json'))
      }
      if (row.attachments?.length) {
        lines.push('', '### 输入附件', '', block(JSON.stringify(row.attachments, null, 2), 'json'))
      }
      lines.push('', '### 提问', '', block(row.prompt))
      if (row.expected) lines.push('', '### 预期结果', '', block(row.expected))
      if (row.verification_rules?.length) {
        lines.push('', '### 产物检查', '', block(JSON.stringify(row.verification_rules, null, 2), 'json'))
      }
    }
  }
  return lines.join('\n') + '\n'
}
