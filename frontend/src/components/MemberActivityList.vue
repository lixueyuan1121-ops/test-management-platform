<template>
  <p v-if="!items.length" class="empty">{{ recent ? '近 7 天暂无完成记录' : '暂无进行中的工作' }}</p>
  <template v-else>
    <ul>
      <li v-for="item in visibleItems" :key="item.kind + item.id" :class="item.kind">
        <div class="item-head">
          <ActivityKindBadge :kind="item.kind" />
          <router-link :to="destination(item)">{{ item.title }}</router-link>
          <span class="state" :class="{ blocked: item.status === 'blocked' || item.status === 'at_risk' }">
            {{ statusLabel(item) }}
          </span>
        </div>
        <div class="meta">
          <span v-if="recent">{{ item.estimated_date ? '记录更新于 ' : '' }}{{ day.format(new Date(item.when)) }}</span>
          <span v-if="item.note">{{ item.note }}</span>
          <router-link v-if="item.kind === 'eval' && !recent" to="/device-board">设备看板</router-link>
        </div>
      </li>
    </ul>
    <button v-if="items.length > 2" class="toggle" :aria-expanded="expanded" @click="expanded = !expanded">
      {{ expanded ? '收起' : '展开其余 ' + (items.length - 2) + ' 项' }}
    </button>
  </template>
</template>

<script setup>
import { computed, ref } from 'vue'
import ActivityKindBadge from './ActivityKindBadge.vue'
import { TASK_STATUS } from '@/utils/taskLedger'

const props = defineProps({ items: { type: Array, required: true }, projectId: Number, recent: Boolean })
const expanded = ref(false)
const visibleItems = computed(() => expanded.value ? props.items : props.items.slice(0, 2))
const day = new Intl.DateTimeFormat('zh-CN', { month: 'numeric', day: 'numeric', timeZone: 'Asia/Shanghai' })

function statusLabel(item) {
  if (item.status === 'ready_online') return '测试完成 · 待上线'
  return TASK_STATUS[item.status]?.label || item.status
}

function destination(item) {
  const query = { project_id: props.projectId }
  if (item.kind === 'task') return { path: '/tasks', query: { ...query, task_id: item.id } }
  if (item.task_id && item.batch_id) return { path: '/eval-tasks', query: { ...query, task_id: item.task_id, batch_id: item.batch_id } }
  return { path: '/eval-results', query: { ...query, batch_id: item.batch_id || undefined, run_id: item.batch_id ? undefined : item.id } }
}
</script>

<style scoped>
ul { list-style:none; padding:0; margin:0; display:grid; gap:12px; }
.item-head, .meta { display:flex; align-items:baseline; flex-wrap:wrap; gap:4px 8px; }
.item-head a { color:var(--tech-fg); font-weight:600; text-decoration:none; overflow-wrap:anywhere; }
a:hover { text-decoration:underline; }
.state { font-size:12px; color:var(--tech-muted); background:var(--tech-panel-2); padding:1px 6px; border-radius:4px; }
.blocked { color:var(--el-color-danger); }
.meta, .empty { font-size:12px; line-height:1.6; color:var(--tech-muted); overflow-wrap:anywhere; }
.meta { margin-top:3px; }
.empty { margin:0; }
.meta a, .toggle { color:var(--el-color-primary); }
.toggle { cursor:pointer; font:inherit; font-size:12px; padding:0; margin-top:10px; border:0; background:transparent; }
</style>
