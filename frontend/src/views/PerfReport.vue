<template>
  <div class="perf-report functional-workspace">
    <WorkspacePage title="性能报告">
      <template #actions>
        <el-select v-model="currentSet" placeholder="选报告集" style="width:200px" @change="onSetChange">
          <el-option label="（全部采集）" :value="0" />
          <el-option v-for="s in sets" :key="s.id" :label="`${s.name}（${s.completed_count}）`" :value="s.id" />
        </el-select>
        <el-button size="small" :disabled="!currentSet" @click="onRename">重命名</el-button>
        <el-button size="small" :disabled="!currentSet" @click="openThresholds">性能红线</el-button>
        <el-button size="small" :icon="Refresh" title="刷新性能报告" aria-label="刷新性能报告" :loading="loading" @click="load" />
      </template>
      <template #filters>
        <el-select v-model="scenarioFilter" placeholder="全部场景" clearable size="small" style="width:130px" @change="load">
          <el-option v-for="s in scenarioOptions" :key="s" :label="s" :value="s" />
        </el-select>
        <span class="sub">{{ headSub }}</span>
      </template>

    <el-skeleton v-if="loading" :rows="6" animated />
    <el-result v-else-if="loadError" icon="error" title="性能报告加载失败">
      <template #extra><el-button type="primary" @click="load">重新加载</el-button></template>
    </el-result>
    <el-empty v-else-if="!groups.length" :description="currentSet ? '该报告集下暂无已完成的采集' : '暂无性能数据，先在「任务下发」建报告集并采集'" />

    <template v-else>
      <div v-if="verdict" class="verdict" :class="verdict.tone">{{ verdict.text }}</div>

      <div v-if="kpis.length" class="kpi-row">
        <div v-for="(k, i) in kpis" :key="i" class="kpi-card" :class="k.rate">
          <div class="kpi-scene">{{ k.scenario }}</div>
          <div class="kpi-label">{{ k.label }}</div>
          <div v-if="k.single" class="kpi-val">{{ fmtVal(k.value, k.unit) }}</div>
          <div v-else class="kpi-val">{{ fmtVal(k.aVal, k.unit) }} <span class="kpi-vs">vs</span> {{ fmtVal(k.bVal, k.unit) }}</div>
          <div v-if="!k.single" class="kpi-delta">{{ k.deltaText }}</div>
        </div>
      </div>

      <section v-for="g in groups" :key="g.scenario" class="scene-card">
          <div class="scene-head">
            <span class="scene-name">{{ g.scenario }}</span>
            <span class="scene-objs">{{ g.objects.map(o => o.variant).join('  ·  ') }}</span>
            <el-select v-model="metricByScene[g.scenario]" size="small" style="width:130px" @change="renderCharts">
              <el-option v-for="m in metricOptions" :key="m.key" :label="m.label" :value="m.key" />
            </el-select>
          </div>
        <el-table :data="dimRows(g)" size="small" class="cmp-table" :show-overflow-tooltip="true">
          <el-table-column prop="label" label="指标" width="120" />
          <el-table-column v-for="o in g.objects" :key="o.variant" :label="o.variant" min-width="100">
            <template #default="{ row }">{{ row.vals[o.variant] }}</template>
          </el-table-column>
        </el-table>
        <div :ref="(el) => setChartRef(g.scenario, el)" class="chart"></div>
      </section>
    </template>
    </WorkspacePage>

    <!-- 性能红线:超线的采集完成即推飞书告警 -->
    <el-dialog v-model="thVisible" title="性能红线（阈值告警）" width="560px" :show-close="!thSaving" :close-on-click-modal="!thSaving" :close-on-press-escape="!thSaving">
      <el-alert type="info" :closable="false" show-icon class="th-tip"
        title="给本报告集设红线：采集完成时逐指标比对，超线自动推送推推告警（需配置通知通道）。留空=不检查该指标。" />
      <el-form label-position="top" class="threshold-form">
        <el-form-item v-for="row in thRows" :key="row.key" :label="`${row.label}${row.unit ? `（${row.unit}）` : ''} · ${row.lowGood ? '不得超过' : '不得低于'}`">
          <el-input-number v-model="row.limit" :min="0" :controls="false" :disabled="thSaving" style="width:100%" placeholder="留空不检查" :aria-label="row.label" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button :disabled="thSaving" @click="thVisible = false">取消</el-button>
        <el-button type="primary" :loading="thSaving" @click="saveThresholds">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { withChartTheme, useChartTheme } from '@/utils/theme'

import WorkspacePage from '@/components/WorkspacePage.vue'
import { Refresh } from '@element-plus/icons-vue'
import '@/styles/workspace-overlays.css'
import { ref, reactive, computed, onMounted, nextTick, onBeforeUnmount } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import * as echarts from 'echarts/core'
import { LineChart } from 'echarts/charts'
import { GridComponent, LegendComponent, TooltipComponent } from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'
import { perfReport, listPerfSets, renamePerfSet, setPerfThresholds } from '@/api'
import { groupByScenario, buildVerdict, pickKpis, DIMENSIONS, fmtVal } from '@/utils/perf-report-logic'

echarts.use([LineChart, GridComponent, LegendComponent, TooltipComponent, CanvasRenderer])

const loading = ref(false)
const loadError = ref(false)
let loadVersion = 0
let disposed = false
const groups = ref([])
const verdict = ref(null)
const kpis = ref([])
const scenarioFilter = ref('')
const scenarioOptions = ref([])
const sets = ref([])
const currentSet = ref(0)
const metricByScene = reactive({})
const chartRefs = {}
const charts = {}

const currentSetName = computed(() => (currentSet.value ? (sets.value.find((s) => s.id === currentSet.value)?.name || '') : ''))
const headSub = computed(() => (currentSet.value ? `报告集：${currentSetName.value}` : 'nami-perfdog · 全部采集'))

const metricOptions = [
  { key: 'cpuPct', label: 'CPU %' },
  { key: 'memMB', label: '内存 MB' },
  { key: 'fps', label: 'FPS' },
  { key: 'gpuPct', label: 'GPU %' },
  { key: 'jsHeapMB', label: 'JS 堆 MB' },
  { key: 'netRttMs', label: '网络 RTT' },
  { key: 'pingMs', label: 'Ping ms' },
]

function setChartRef(scene, el) { if (el) chartRefs[scene] = el }
function disposeCharts() { Object.keys(charts).forEach((k) => { charts[k].dispose(); delete charts[k] }) }

async function loadSets() { try { sets.value = await listPerfSets() } catch { sets.value = [] } }

async function load() {
  if (disposed) return
  const version = ++loadVersion
  loading.value = true
  loadError.value = false
  disposeCharts()   // 切集/刷新前清旧图，避免残留
  try {
    const params = {}
    if (scenarioFilter.value) params.scenario = scenarioFilter.value
    if (currentSet.value) params.report_set_id = currentSet.value
    const payload = await perfReport(params)
    if (version !== loadVersion) return
    const gs = groupByScenario(payload)
    groups.value = gs
    verdict.value = buildVerdict(gs)
    kpis.value = pickKpis(gs)
    if (!scenarioFilter.value) scenarioOptions.value = gs.map(group => group.scenario)
    gs.forEach((g) => { if (!metricByScene[g.scenario]) metricByScene[g.scenario] = 'cpuPct' })
    await nextTick()
    if (version !== loadVersion) return
    loading.value = false
    await nextTick()
    if (version !== loadVersion) return
    renderCharts()
  } catch {
    if (version === loadVersion) {
      groups.value = []
      verdict.value = null
      kpis.value = []
      loadError.value = true
    }
  } finally {
    if (version === loadVersion) loading.value = false
  }
}

function onSetChange() { scenarioFilter.value = ''; load() }

async function onRename() {
  const cur = sets.value.find((s) => s.id === currentSet.value)
  try {
    const { value } = await ElMessageBox.prompt('新名称', '重命名报告集', { inputValue: cur?.name || '', confirmButtonText: '保存', cancelButtonText: '取消' })
    await renamePerfSet(currentSet.value, (value || cur.name).trim())
    await loadSets(); ElMessage.success('已重命名')
  } catch { /* 取消 */ }
}

function dimRows(g) {
  return DIMENSIONS.filter((d) => d.key !== 'sampleCount').map((d) => {
    const vals = {}
    g.objects.forEach((o) => { vals[o.variant] = fmtVal(d.get(o.meta), d.unit) })
    return { label: d.label, vals }
  })
}

// ---- 性能红线(阈值告警):后端 perf_guard.METRIC_DEFS 的可配指标子集 ----
const TH_KEYS = ['ttftMs', 'cpuPeak', 'cpuAvg', 'memDelta', 'memPeak', 'memTrendMB', 'gpuPeak', 'fpsAvg', 'wsRtt', 'ping']
const thVisible = ref(false)
const thRows = ref([])
const thSaving = ref(false)

function openThresholds() {
  const cur = sets.value.find((s) => s.id === currentSet.value)
  const saved = cur?.thresholds || {}
  thRows.value = DIMENSIONS.filter((d) => TH_KEYS.includes(d.key)).map((d) => {
    const rule = saved[d.key] || {}
    return {
      key: d.key, label: d.label, unit: d.unit, lowGood: d.lowGood !== false,
      limit: d.lowGood !== false ? (rule.max ?? undefined) : (rule.min ?? undefined),
    }
  })
  thVisible.value = true
}

async function saveThresholds() {
  const payload = {}
  for (const r of thRows.value) {
    if (r.limit === undefined || r.limit === null || r.limit === '') continue
    payload[r.key] = r.lowGood ? { max: Number(r.limit) } : { min: Number(r.limit) }
  }
  thSaving.value = true
  try {
    await setPerfThresholds(currentSet.value, payload)
    ElMessage.success(Object.keys(payload).length ? '红线已保存' : '红线已清空')
    thVisible.value = false
    await loadSets()
  } catch { /* 拦截器已提示 */ } finally { thSaving.value = false }
}

function renderCharts() {
  groups.value.forEach((g) => {
    const el = chartRefs[g.scenario]
    if (!el) return
    const metric = metricByScene[g.scenario] || 'cpuPct'
    let c = charts[g.scenario]
    if (!c) { c = echarts.init(el); charts[g.scenario] = c }
    const series = g.objects.map((o) => ({
      name: o.variant,
      type: 'line',
      showSymbol: false,
      smooth: true,
      connectNulls: true,
      data: (o.samples || []).filter((s) => s.metric === metric).map((s) => [+(s.t / 1000).toFixed(1), s.value]),
    }))
    c.setOption(withChartTheme({
      tooltip: { trigger: 'axis' },
      legend: { data: g.objects.map((o) => o.variant), top: 0 },
      grid: { left: 48, right: 16, top: 28, bottom: 30 },
      xAxis: { type: 'value', name: '秒', axisLabel: { formatter: '{value}s' } },
      yAxis: { type: 'value', scale: true },
      series,
    }), true)
    c.resize()
  })
}

const onResize = () => Object.values(charts).forEach((c) => c.resize())
onMounted(async () => { window.addEventListener('resize', onResize); await loadSets(); await load() })
onBeforeUnmount(() => {
  disposed = true
  loadVersion++
  window.removeEventListener('resize', onResize)
  disposeCharts()
})

useChartTheme(renderCharts)
</script>

<style scoped>
.th-tip { margin-bottom: 10px; }
.threshold-form { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:0 16px; }
@media (max-width:600px) { .threshold-form { grid-template-columns:1fr; } }
.th-op { font-size: 12px; color: var(--tech-muted); margin-right: 8px; }
.toolbar { display: flex; justify-content: space-between; align-items: center; margin-bottom: 14px; }
.title { font-size: 18px; font-weight: 600; }
.title .sub { font-size: 12px; color: var(--tech-muted); font-weight: 400; margin-left: 8px; }
.ops { display: flex; gap: 8px; align-items: center; }
.verdict { padding: 10px 14px; border-radius: var(--tech-radius); font-size: 14px; margin-bottom: 14px; border-left: 4px solid var(--tech-line); background: var(--tech-panel-2); }
.verdict.better, .verdict.slightly-better { border-left-color: var(--tech-success); background: var(--tech-success-bg); }
.verdict.worse { border-left-color: var(--tech-danger); background: var(--tech-danger-bg); }
.verdict.mixed { border-left-color: var(--tech-warn); background: var(--tech-warn-bg); }
.kpi-row { display: flex; flex-wrap: wrap; gap: 12px; margin-bottom: 16px; }
.kpi-card { min-width: 150px; flex: 1; padding: 12px 14px; border-radius: var(--tech-radius); background: var(--tech-panel); border: 1px solid var(--tech-line); border-top: 3px solid var(--tech-line); }
.kpi-card.good { border-top-color: var(--tech-success); }
.kpi-card.mid { border-top-color: var(--tech-warn); }
.kpi-card.bad { border-top-color: var(--tech-danger); }
.kpi-scene { font-size: 12px; color: var(--tech-muted); }
.kpi-label { font-size: 13px; color: var(--tech-muted); margin: 2px 0 6px; }
.kpi-val { font-size: 18px; font-weight: 600; font-family: 'JetBrains Mono', ui-monospace, monospace; }
.kpi-vs { font-size: 12px; color: var(--tech-muted); font-weight: 400; }
.kpi-delta { font-size: 12px; color: var(--tech-muted); margin-top: 4px; }
.scene-card { padding: 20px 0; border-top: 1px solid var(--el-border-color); }
.scene-head { display: flex; flex-wrap: wrap; align-items: center; gap: 12px; padding-bottom: 12px; }
.scene-name { font-size: 15px; font-weight: 600; }
.scene-objs { font-size: 12px; color: var(--tech-muted); flex: 1; overflow-wrap: anywhere; min-width: 100px; }
.cmp-table { margin-bottom: 14px; }
.chart { width: 100%; height: 280px; }
</style>
