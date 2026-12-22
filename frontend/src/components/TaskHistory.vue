<template>
  <section class="history" aria-label="任务变更记录">
    <header>
      <strong>变更记录</strong>
      <small>北京时间 · 最新在前</small>
    </header>
    <p v-if="loading" role="status">正在加载变更记录…</p>
    <p v-else-if="failed" role="alert">
      变更记录加载失败
      <el-button link type="primary" @click="emit('retry')">重试</el-button>
    </p>
    <p v-else-if="!events.length">暂无变更记录</p>
    <template v-else>
      <p v-if="events[0].source === 'legacy'" class="notice">早期记录不完整，仅展示可核实的时间。历史派单时间取自通知生成记录。</p>
      <ol>
        <li v-for="(event, i) in visibleEvents" :key="i">
          <time :datetime="event.time">{{ event.time.slice(0, 19).replace('T', ' ') }}</time>
          <div class="change">
            <div v-if="event.kind === 'created'">
              {{ ['copy','duplicate'].includes(event.source) ? '复制创建任务' : '创建任务' }}
              <span v-if="event.to_status"> · {{ label(event.to_status) }}</span>
            </div>
            <div v-else-if="event.kind === 'assignment'">分配任务</div>
            <div v-else-if="event.to_status" class="transition">
              <template v-if="event.from_status">
                <span>{{ label(event.from_status) }}</span>
                <span aria-label="变更为">→</span>
              </template>
              <el-tag size="small" :type="TASK_STATUS[event.to_status]?.type || 'info'">{{ label(event.to_status) }}</el-tag>
            </div>
            <div v-if="event.from_owners && event.to_owners">转派：{{ event.from_owners }} → {{ event.to_owners }}</div>
            <div v-else-if="event.to_owners">分配给 {{ event.to_owners }}</div>
            <div v-else-if="event.from_owners">取消指派：{{ event.from_owners }}</div>
            <small>{{ [event.actor, sources[event.source]].filter(Boolean).join(' · ') }}</small>
          </div>
        </li>
      </ol>
      <el-button v-if="events.length > limit" link type="primary" size="small" :aria-expanded="expanded" @click="expanded = !expanded">
        {{ expanded ? '收起记录' : '查看全部 ' + events.length + ' 条记录' }}
      </el-button>
    </template>
  </section>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import { TASK_STATUS } from '@/utils/taskLedger'

const props = defineProps({ events: { type: Array, default: () => [] }, loading: Boolean, failed: Boolean })
const emit = defineEmits(['retry'])
const limit = 5
const expanded = ref(false)
watch(() => props.events, () => { expanded.value = false })
const visibleEvents = computed(() => props.events.slice(expanded.value ? 0 : -limit).reverse())
const sources = {
  manual: '手动操作', sync: '自动同步', report: '日报联动', ingest: '机器人提测',
  copy: '复制昨日', duplicate: '复制为新任务', import: '用例导入', reconcile: '台账同步', legacy: '历史记录',
}
const label = status => TASK_STATUS[status]?.label || status
</script>

<style scoped>
.history { margin:16px 0; padding:14px 16px; border-radius:12px; background:var(--tech-panel-2); border:1px solid var(--tech-line); }
header, .transition { display:flex; align-items:center; gap:8px; }
header { justify-content:space-between; font-size:14px; }
small, p, time { color:var(--tech-muted); font-size:12px; }
p { margin:10px 0 0; line-height:1.6; }
ol { padding:0; list-style:none; margin:14px 0 0; }
li { display:grid; grid-template-columns:150px 1fr; position:relative; gap:10px; line-height:20px; padding:0 0 13px 18px; }
li:last-child { padding-bottom:0; }
li:not(:last-child)::before { content:''; position:absolute; width:1px; top:10px; bottom:-10px; left:4px; background:var(--tech-line-strong); }
li::after { content:''; position:absolute; left:1px; top:7px; width:7px; height:7px; border-radius:50%; background:var(--tech-muted); }
li:first-child::after { background:var(--el-color-primary); box-shadow:0 0 0 4px var(--el-color-primary-light-8); }
li:first-child time { color:var(--el-color-primary); font-weight:600; }
time { font-variant-numeric:tabular-nums; white-space:nowrap; }
.change { overflow-wrap:anywhere; }
.history > .el-button { margin:12px 0 0 14px; }
@media (max-width:540px) { li { grid-template-columns:1fr; gap:2px; } }
</style>
