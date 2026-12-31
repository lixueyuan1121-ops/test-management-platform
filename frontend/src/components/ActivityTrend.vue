<template>
  <section class="trend">
    <header><div><h2>近 7 天完成趋势</h2><span class="sum">{{ scopedStats.recent }}</span><small>项已结束</small></div>
      <div class="legend"><span><i :class="kind || 'task'"></i>{{ kind === 'eval' ? '对话测评' : '功能测试' }}</span></div>
    </header>
    <div class="chart" aria-label="按北京时间统计的每日结束项数">
      <div class="axis" aria-hidden="true"><span>{{ scopedStats.ceiling }}</span><span>{{ scopedStats.ceiling / 2 }}</span><span>0</span></div>
      <div class="plot">
        <button v-for="(day, index) in scopedStats.days" :key="day.key" :aria-label="dayAriaLabel(day)"
          @click="$emit('inspect', day)">
          <span class="bar"><i class="task" :style="{height: day.task / scopedStats.ceiling * 100 + '%'}"></i><i class="eval" :style="{height: day.eval / scopedStats.ceiling * 100 + '%'}"></i></span>
          <span class="value">{{ day.items.length }}</span><span class="date">{{ index === 6 ? '今天' : day.label }}</span>
        </button>
      </div>
    </div>
  </section>
</template>
<script setup>
import { computed } from 'vue'

const props = defineProps({ stats: { type: Object, required: true }, kind: { type: String, default: '' } })
defineEmits(['inspect'])

const scopedStats = computed(() => {
  if (!props.kind) return props.stats
  const days = props.stats.days.map(day => ({
    ...day,
    task: props.kind === 'task' ? day.task : 0,
    eval: props.kind === 'eval' ? day.eval : 0,
    items: day.items.filter(item => item.kind === props.kind),
  }))
  const peak = Math.max(2, ...days.map(day => day.items.length))
  return { ...props.stats, days, recent: days.reduce((total, day) => total + day.items.length, 0), ceiling: Math.ceil(peak / 2) * 2 }
})

function dayAriaLabel(day) {
  if (props.kind === 'task') return `${day.key}，功能测试 ${day.task} 项`
  if (props.kind === 'eval') return `${day.key}，对话测评 ${day.eval} 项`
  return `${day.key}，功能测试 ${day.task} 项，对话测评 ${day.eval} 项`
}
</script>
<style scoped>
.trend { padding:22px 24px 19px; min-width:0; }
header,.legend,.legend span { display:flex; }
header { justify-content:space-between; gap:10px; align-items:flex-start; }
h2 { margin:0 0 6px; font-size:16px; }
.sum { font:600 31px/1.1 var(--board-num); letter-spacing:-1px; }
small,.legend,.date,.axis { color:var(--tech-muted); font-size:12px; }
small { margin-left:7px; }
.legend { gap:12px; flex-wrap:wrap; }
.legend span { align-items:center; gap:5px; white-space:nowrap; }
.legend i { width:9px; height:9px; border-radius:3px; }
.task { background:var(--board-task); }
.eval { background:var(--board-eval); }
.chart { display:flex; gap:10px; margin-top:19px; padding-bottom:25px; }
.axis { display:flex; flex-direction:column; justify-content:space-between; text-align:right; min-width:16px; line-height:1; }
.plot { display:flex; justify-content:space-around; flex:1; height:103px; border-bottom:1px solid var(--tech-line); background:repeating-linear-gradient(to bottom,var(--tech-line) 0 1px,transparent 1px 50%); }
button { position:relative; height:100%; width:13%; border:0; cursor:pointer; padding:0; background:transparent; color:var(--tech-text); display:flex; justify-content:center; align-items:end; }
button:hover,button:focus-visible { background:var(--tech-panel-2); }
.bar { display:flex; flex-direction:column-reverse; height:100%; width:clamp(12px,44%,42px); justify-content:flex-start; }
.bar i { display:block; flex:none; }
.bar i:last-child { border-radius:4px 4px 0 0; }
.value { position:absolute; bottom:100%; opacity:0; background:var(--tech-fg); color:var(--tech-panel); border-radius:4px; padding:2px 5px; }
button:hover .value,button:focus-visible .value { opacity:1; }
.date { position:absolute; top:calc(100% + 8px); font-variant-numeric:tabular-nums; white-space:nowrap; }
@media(max-width:600px){.trend {padding:18px}.legend{gap:6px}}
</style>
