<template>
  <div class="owner-view" v-loading="loading">
    <aside class="panel roster">
      <header><h2>成员负荷 <small>{{ people.length }} 人</small></h2><small>按未完成数升序</small></header>
      <button v-if="unassigned" class="queue" :aria-pressed="focus === unassigned" @click="select(unassigned)">
        <el-icon><User /></el-icon>待分配 <strong>{{ unassigned.open }}</strong><el-icon><ArrowRight /></el-icon>
      </button>
      <div class="columns"><span>测试负责人</span><span>未完成 / 总数</span></div>
      <div class="people">
        <button v-for="person in people" :key="person.id" class="person" :aria-pressed="focus === person"
                :aria-label="person.name + '，未完成 ' + person.open + ' 项，共 ' + person.rows.length + ' 项'"
                @click="select(person)">
          <span class="avatar" :style="{ '--hue': (person.id * 47 % 115) + 155 }">{{ person.name.slice(0, 1) }}</span>
          <span class="bar-area">
            <span class="person-name" :title="person.member.username">{{ person.name }}</span>
            <span class="track" :title="breakdown(person)">
              <i v-for="s in loadSegments" :key="s.key" :style="{ background: s.color, width: (100 * person[s.key] / peak) + '%' }"></i>
            </span>
          </span>
          <span class="count"><b>{{ person.open }}</b> / {{ person.rows.length }}</span>
        </button>
        <p v-if="!people.length && !loading" class="hint">当前范围内没有可分配的测试成员</p>
      </div>
      <div class="legend">
        <span v-for="s in loadSegments" :key="s.key"><i :style="{ background: s.color }"></i>{{ s.label }}</span>
      </div>
      <button v-if="other.rows.length" class="queue other" :aria-pressed="focus === other" @click="select(other)">
        其他负责人 <strong>{{ other.rows.length }}</strong><el-icon><ArrowRight /></el-icon>
      </button>
    </aside>

    <section v-if="focus && !loading" class="panel tasks-pane">
      <header>
        <h2>{{ focus === unassigned ? '待分配任务' : focus.name + '的任务' }}</h2>
        <el-button v-if="focus.member" type="primary" :icon="Plus" size="small" @click="emit('create', focus.id)">给{{ focus.name }}派任务</el-button>
      </header>
      <p v-if="focus === other" class="hint">这些任务的负责人均为访客、已停用或已离开项目的成员，可编辑任务重新指派。</p>
      <div v-if="focus.member && focus.open + focus.done" class="progress">
        <span>已完成测试 <b>{{ focus.done }} / {{ focus.open + focus.done }}</b> 项{{ focus.closed ? '（不含已关闭）' : '' }}</span>
        <span class="completion-track"><i :style="{ width: completion + '%' }"></i></span>
        <strong>{{ completion }}%</strong>
      </div>
      <nav aria-label="任务进度">
        <button v-for="item in tabs" :key="item.id" :aria-pressed="tab === item.id" @click="tab = item.id">
          {{ item.label }} <strong>{{ item.count }}</strong>
        </button>
      </nav>
      <div v-if="!visibleRows.length" class="empty">
        <el-icon><List /></el-icon>
        <span>{{ tab === 'all' ? '当前筛选范围内暂无任务' : '当前分类暂无任务' }}</span>
        <el-button v-if="focus.member && unassigned?.open" link type="primary" @click="select(unassigned)">查看待分配任务（{{ unassigned.open }}）</el-button>
      </div>
      <article v-for="row in visibleRows" :key="row.id">
        <div class="row-title">
          <el-tag :type="TASK_STATUS[row.status]?.type || 'info'" size="small">{{ TASK_STATUS[row.status]?.label || row.status }}</el-tag>
          <button class="task-link" :title="row.title" @click="emit('detail', row)">{{ row.title }}</button>
          <el-button link type="primary" size="small" @click="emit('edit', row)">{{ focus === unassigned && !['ready_online','online','closed'].includes(row.status) ? '分配' : '编辑' }}</el-button>
        </div>
        <div class="meta">
          <span>任务ID {{ row.id }}</span>
          <b v-if="row.priority" :class="{ urgent: ['p0','p1'].includes(row.priority) }">{{ row.priority.toUpperCase() }}</b>
          <span v-if="row.sub_product">{{ row.sub_product }}</span>
          <span v-if="row.target_version">{{ row.target_version }}</span>
          <span v-if="focus === other || row.assigned_to_ids?.length > 1">负责人 {{ row.assigned_to_name }}</span>
          <span>{{ row.is_carried ? '顺延自' : '分配日' }} {{ row.assigned_date }}</span>
          <span v-if="row.expected_completion">预计完成 {{ row.expected_completion }}</span>
          <span v-if="row._summary?.total">验收通过 {{ row._summary.passed }}/{{ row._summary.total }}</span>
          <span v-if="hasRisk(row) && !['blocked','at_risk'].includes(row.status)" class="urgent">{{ row.affects_release ? '影响发版' : RISK_META[row.risk_level]?.label }}</span>
        </div>
        <p v-if="row.progress_note" class="note" :title="row.progress_note"><b>进度</b>{{ row.progress_note }}</p>
        <p v-if="row.next_action" class="note" :title="row.next_action"><b>下一步</b>{{ row.next_action }}</p>
      </article>
      <el-pagination v-if="items.length > pageSize" v-model:current-page="page" small layout="prev, pager, next" :pager-count="5" :page-size="pageSize" :total="items.length" />
    </section>
  </div>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import { ArrowRight, List, Plus, User } from '@element-plus/icons-vue'
import { TASK_STATUS, RISK_META, hasRisk } from '@/utils/taskLedger'
import { loadSegments, ownerTaskRows } from '@/utils/taskOwnerView'

const props = defineProps({
  people: Array, unassigned: Object, other: Object, peak: Number, loading: Boolean,
})
const emit = defineEmits(['detail', 'edit', 'create'])
const selected = ref(null)
const tab = ref('all')
const page = ref(1)
const pageSize = 12
const focus = computed(() => {
  const { people, unassigned, other } = props
  if (selected.value === '__unset' && unassigned) return unassigned
  if (selected.value === 'other' && other.rows.length) return other
  return people.find(p => p.id === selected.value) || people.find(p => p.open) ||
    (unassigned?.open && unassigned) || people[0] || (other.rows.length && other) || unassigned
})
function select(person) {
  selected.value = person.id
  tab.value = 'all'
  page.value = 1
}
function breakdown(person) {
  return loadSegments.map(s => s.label + ' ' + person[s.key]).join(' · ')
}
const completion = computed(() => {
  const { open, done } = focus.value
  return open ? Math.min(99, Math.round(done / (open + done) * 100)) : 100
})
const tabs = computed(() => [
  { id: 'all', label: '全部', count: focus.value.rows.length },
  { id: 'open', label: '未完成', count: focus.value.open },
  { id: 'done', label: '测试完成 / 已上线', count: focus.value.done },
  { id: 'closed', label: '已关闭', count: focus.value.closed },
])
const items = computed(() => focus.value ? ownerTaskRows(focus.value.rows, tab.value) : [])
const visibleRows = computed(() => items.value.slice((page.value - 1) * pageSize, page.value * pageSize))
watch(items, () => { page.value = 1 })
</script>

<style scoped>
.owner-view { display:grid; grid-template-columns:minmax(315px, 30%) minmax(0, 1fr); gap:16px; align-items:start; min-height:260px; font-size:13px; font-variant-numeric:tabular-nums; color:var(--tech-fg); }
.panel { background:var(--tech-panel); border:1px solid var(--tech-line); border-radius:14px; box-shadow:var(--tech-shadow); padding:18px; min-width:0; }
header, .queue, .columns, .person, nav, .legend, .legend span, .row-title, .meta { display:flex; align-items:center; gap:8px; }
header, .columns { justify-content:space-between; }
header { flex-wrap:wrap; }
h2 { margin:0; font-size:16px; overflow-wrap:anywhere; }
small, .columns, .hint, .meta, .legend, .empty, .count { color:var(--tech-muted); font-weight:400; font-size:12px; }
h2 small { margin-left:6px; }
button:not(.el-button) { font:inherit; color:inherit; text-align:left; background:transparent; border:0; padding:0; cursor:pointer; }
button.queue,button.person { width:100%; border-radius:9px; padding:11px; }
button.queue { background:var(--tech-panel-2); margin-top:16px; font-weight:600; }
.queue strong { margin-left:auto; font-size:16px; }
.columns { margin:18px 10px 6px; }
.people { max-height:clamp(260px, 46dvh, 640px); overflow:auto; }
button.person { gap:12px; }
button.person:hover,button.queue:hover { background:var(--tech-panel-2); }
button.person[aria-pressed=true],button.queue[aria-pressed=true] { background:var(--el-color-primary-light-9); color:var(--el-color-primary); box-shadow:inset 0 0 0 1px var(--el-color-primary-light-5); }
.avatar { flex:none; width:32px; line-height:32px; border-radius:50%; text-align:center; font-weight:600; background:hsl(var(--hue) 70% 93%); color:hsl(var(--hue) 60% 36%); }
.bar-area { flex:1; min-width:0; }
.person-name { display:block; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; font-weight:600; }
.track { display:flex; height:6px; overflow:hidden; margin-top:7px; border-radius:5px; background:var(--tech-line); }
.count { min-width:52px; text-align:right; }
.count b { font-size:18px; color:var(--tech-fg); }
.legend { display:grid; grid-template-columns:1fr 1fr; padding:14px 6px 0; border-top:1px solid var(--tech-line); margin-top:10px; }
.legend i { width:8px; height:8px; border-radius:3px; }
.progress { margin-top:18px; display:flex; gap:14px; align-items:center; font-size:12px; color:var(--tech-muted); }
.progress b { color:var(--tech-fg); font-size:14px; }
.progress strong { font-size:16px; color:var(--tech-fg); }
.completion-track { flex:1; background:var(--tech-line); height:8px; border-radius:6px; overflow:hidden; }
.completion-track i { display:block; height:100%; background:#19af94; border-radius:inherit; }
nav { flex-wrap:wrap; border-bottom:1px solid var(--tech-line); margin-top:12px; gap:4px 20px; }
nav button:not(.el-button) { padding:10px 0; color:var(--tech-muted); border-bottom:2px solid transparent; }
nav button[aria-pressed=true]:not(.el-button) { color:var(--el-color-primary); border-color:currentColor; font-weight:600; }
nav strong { margin-left:3px; }
article { padding:16px 0; }
article + article { border-top:1px solid var(--tech-line); }
.row-title { align-items:flex-start; }
button.task-link { flex:1; font-size:14px; line-height:20px; font-weight:600; }
.task-link, .note { overflow-wrap:anywhere; display:-webkit-box; -webkit-line-clamp:2; -webkit-box-orient:vertical; overflow:hidden; }
button.task-link:hover { color:var(--el-color-primary); }
.meta { margin-top:8px; flex-wrap:wrap; gap:5px 14px; overflow-wrap:anywhere; }
.urgent { color:var(--el-color-danger); }
.note { margin:8px 0 0; line-height:1.6; white-space:pre-line; }
.note b { font-size:12px; color:var(--tech-muted); font-weight:500; margin-right:10px; }
.empty { display:grid; justify-items:center; gap:12px; padding:64px 0; }
.empty .el-icon { font-size:30px; }
@media(max-width:1000px) {
  .owner-view { grid-template-columns:minmax(0, 1fr); }
  .people { max-height:220px; }
  .panel { padding:14px; }
}
</style>
