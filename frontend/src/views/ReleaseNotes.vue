<template>
  <div class="release-notes functional-workspace">
    <WorkspacePage title="发版记录">
      <template #actions>
          <el-select v-model="pid" :disabled="dialog.visible || productDialog.visible || deleting" placeholder="全部项目" clearable size="small" style="width:200px" @change="onProjectChange">
            <el-option v-for="p in projects" :key="p.id" :label="p.name" :value="p.id" />
          </el-select>
          <el-button v-if="isAdmin" type="primary" size="small" :disabled="!pid || deleting" @click="openCreate">登记发版</el-button>
      </template>
      <template #selection><el-tabs v-model="activeView"><el-tab-pane label="版本列表" name="list" /><el-tab-pane label="质量概览" name="overview" /></el-tabs></template>
    <div v-show="activeView === 'overview'" class="board">
      <el-result v-if="statsError" icon="error" title="质量概览加载失败"><template #extra><el-button @click="loadStats">重试概览</el-button></template></el-result>
      <el-skeleton v-else-if="statsLoading" :rows="4" animated />
      <div v-show="!statsError && !statsLoading">
      <el-alert v-if="qualityError" title="版本质量档案加载失败" type="warning" :closable="false" show-icon><el-button link type="primary" @click="loadStats">重试档案</el-button></el-alert>
      <div class="stat-row">
        <div class="stat-card"><div class="stat-num">{{ stats.total_releases }}</div><div class="stat-label">发布版本总数</div></div>
        <div class="stat-card"><div class="stat-num">{{ stats.total_reqs }}</div><div class="stat-label">发布需求总数</div></div>
        <div class="stat-card"><div class="stat-num">{{ stats.this_month }}</div><div class="stat-label">本月发版</div></div>
        <div class="stat-card"><div class="stat-num sm">{{ stats.latest_date || '—' }}</div><div class="stat-label">最近发版日期</div></div>
      </div>
      <!-- 版本质量档案:每版一张红黄绿记分卡(选中项目时显示) -->
      <div v-if="quality.length" class="rq-row">
        <div v-for="q in quality" :key="q.release_id" class="rq-card" :class="`rq-${q.grade}`">
          <div class="rq-hd">
            <span class="rq-light" :class="q.grade"></span>
            <span class="rq-ver" :title="q.version">{{ q.version }}</span>
            <span class="rq-date">{{ q.release_date.slice(5) }}</span>
          </div>
          <div class="rq-mid">
            <svg viewBox="0 0 44 44" class="rq-ring">
              <circle cx="22" cy="22" r="18" fill="none" stroke="var(--tech-line)" stroke-width="4"/>
              <circle v-if="q.pass_rate != null" cx="22" cy="22" r="18" fill="none"
                      :stroke="rqRateColor(q.pass_rate)" stroke-width="4" stroke-linecap="round"
                      :stroke-dasharray="`${(q.pass_rate * 1.131).toFixed(1)} 113.1`" transform="rotate(-90 22 22)"/>
              <text x="22" y="26" text-anchor="middle" fill="currentColor" font-size="12"
                    font-family="'JetBrains Mono',monospace" font-weight="700">{{ q.pass_rate != null ? Math.round(q.pass_rate) : '--' }}</text>
            </svg>
            <div class="rq-rl">执行通过率
              <span class="rq-scope" :class="q.exec_scope"
                    :title="q.exec_scope === 'linked' ? '实体关联:只统计显式挂到本版本的执行(上线checklist下发时选版本)' : '时间窗近似:上版发布日到本版发布日间的未挂接执行'">
                {{ q.exec_scope === 'linked' ? '实体' : '窗口' }}</span>
              <br/><span class="rq-sub">{{ q.exec_passed }}/{{ q.exec_total }} · {{ q.req_count }} 需求</span>
              <span v-if="q.checklist_total" class="rq-sub rq-ck" :class="{ full: q.checklist_passed === q.checklist_total }">
                · 清单 {{ q.checklist_passed }}/{{ q.checklist_total }}</span>
              <span v-if="q.req_coverage" class="rq-sub rq-ck"
                    :class="{ full: q.req_coverage.passed === q.req_coverage.total }"
                    :title="`需求覆盖:全过 ${q.req_coverage.passed} / 有失败 ${q.req_coverage.failing} / 共 ${q.req_coverage.total}`">
                · 需求 {{ q.req_coverage.passed }}/{{ q.req_coverage.total }}</span>
            </div>
          </div>
          <div class="rq-ft">
            <span class="rq-bug" :class="{ zero: !q.bugs_found }">{{ q.bugs_found }} bug</span>
            <span class="rq-iss" :class="{ zero: !(q.issues_open.blocker + q.issues_open.major) }">{{ q.issues_open.blocker + q.issues_open.major }} 高危遗留</span>
          </div>
        </div>
      </div>
      <div class="chart-wrap">
        <div class="chart-title">近 12 个月发版趋势</div>
        <div ref="chartEl" class="chart" />
      </div>
      </div>
    </div>

    <section v-show="activeView === 'list'" class="list-card">
        <div class="list-head">
          <span>版本列表<span v-if="!pid" class="dim"> · 请选择项目查看明细</span></span>
          <form v-if="pid" class="release-search" role="search" aria-label="发版记录搜索" @submit.prevent="search">
            <el-input v-model="searchInput" size="small" clearable maxlength="200"
                      placeholder="搜索上线内容" aria-label="搜索上线内容" @clear="search" />
            <el-button type="primary" size="small" native-type="submit">搜索</el-button>
          </form>
        </div>
      <div v-if="pid" class="sub-tabs">
        <el-radio-group v-model="subProduct" size="small" @change="reload">
          <el-radio-button :value="''">全部</el-radio-button>
          <el-radio-button v-for="sp in subProducts" :key="sp" :value="sp">{{ sp }}</el-radio-button>
        </el-radio-group>
        <el-button v-if="isAdmin" size="small" plain type="primary" :disabled="productsLoading || productsError || deleting" @click="openProduct">新增产品</el-button>
      </div>
      <el-alert v-if="pid && productsError" title="产品列表加载失败" type="warning" :closable="false" show-icon><el-button link type="primary" @click="loadProducts">重试产品列表</el-button></el-alert>
      <el-result v-if="listError" icon="error" title="版本列表加载失败"><template #extra><el-button @click="load">重试列表</el-button></template></el-result>
      <el-table v-else-if="pid" :data="rows" v-loading="loading" size="small" border stripe :empty-text="keyword ? '未找到包含该关键词的发版记录' : '该项目暂无发版记录'">
        <el-table-column prop="version" label="版本号" width="140" />
        <el-table-column label="子产品" width="150">
          <template #default="{ row }">
            <el-tag v-if="row.sub_product" :type="spType(row.sub_product)" size="small" disable-transitions>{{ row.sub_product }}</el-tag>
            <span v-else class="dim">—</span>
          </template>
        </el-table-column>
        <el-table-column v-if="isApp" label="发版渠道" width="190" align="left" header-align="left">
          <template #default="{ row }">
            <template v-if="row.channel && row.channel.length">
              <el-tag v-for="c in row.channel" :key="c" size="small" class="chan-tag" disable-transitions>{{ c }}</el-tag>
            </template>
            <span v-else class="dim">—</span>
          </template>
        </el-table-column>
        <el-table-column prop="release_date" label="发版日期" width="130" />
        <el-table-column prop="req_count" label="需求数" width="90" align="center" />
        <el-table-column label="上线内容" min-width="240">
          <template #default="{ row }"><span class="one-line">{{ plain(row.content) }}</span></template>
        </el-table-column>
        <el-table-column prop="created_by_name" label="登记人" width="100" />
        <el-table-column label="操作" :width="isAdmin ? 180 : 70" align="center">
          <template #default="{ row }">
            <el-button link type="info" @click="openDetail(row)">详情</el-button>
            <el-button v-if="isAdmin" link type="primary" :disabled="deleting" @click="openEdit(row)">编辑</el-button>
            <el-button v-if="isAdmin" link type="danger" :disabled="deleting" @click="onDel(row)">删除</el-button>
          </template>
        </el-table-column>
      </el-table>
      <el-empty v-else description="从上方选择一个项目查看其版本明细" :image-size="80" />
      <div v-if="pid" class="pager">
        <el-pagination
          v-model:current-page="page" v-model:page-size="pageSize" :total="total"
          :page-sizes="[20, 50, 100]" layout="total, sizes, prev, pager, next" background
          @current-change="load" @size-change="reload"
        />
      </div>
    </section>
    </WorkspacePage>

    <el-drawer v-model="detail.visible" :title="`发版详情 · ${detail.version || ''}`" size="min(720px, 100vw)" @close="detailVersion++">
      <el-skeleton v-if="detail.loading" :rows="6" animated />
      <el-result v-else-if="detail.error" icon="error" title="发版详情加载失败"><template #extra><el-button @click="loadDetail">重试详情</el-button></template></el-result>
      <div v-else-if="detail.row" class="detail">
        <p class="d-row"><span class="d-k">版本号</span> {{ detail.row.version }}</p>
        <p class="d-row"><span class="d-k">子产品</span> {{ detail.row.sub_product || '—' }}</p>
        <p v-if="isApp" class="d-row"><span class="d-k">发版渠道</span> {{ (detail.row.channel && detail.row.channel.length) ? detail.row.channel.join('、') : '—' }}</p>
        <p class="d-row"><span class="d-k">发版日期</span> {{ detail.row.release_date }}</p>
        <p class="d-row"><span class="d-k">需求数</span> {{ detail.row.req_count }}</p>
        <p class="d-row"><span class="d-k">登记人</span> {{ detail.row.created_by_name || '—' }}</p>
        <p class="d-row"><span class="d-k">上线内容</span></p>
        <div v-if="detail.row.content" class="md-body" v-html="renderMarkdown(detail.row.content)" />
        <div v-else class="d-empty">（未填写）</div>
        <p class="d-row"><span class="d-k">备忘</span></p>
        <pre class="d-pre">{{ detail.row.memo || '（无）' }}</pre>
        <template v-if="detail.row.tasks?.length">
          <p class="d-row"><span class="d-k">关联任务</span> {{ detail.row.tasks.length }} 项</p>
          <ul><li v-for="task in detail.row.tasks" :key="task.id">#{{ task.id }} · {{ task.title }}</li></ul>
        </template>
      </div>
    </el-drawer>

    <el-dialog v-if="dialog.visible" v-model="dialog.visible" :show-close="!dialog.saving" :close-on-click-modal="!dialog.saving" :close-on-press-escape="!dialog.saving" :title="dialog.id ? '编辑发版' : '登记发版'" width="640px">
      <el-form :model="form" :disabled="dialog.saving" label-width="90px">
        <el-form-item label="版本号" required><el-input v-model="form.version" placeholder="如 v2.3.0" /></el-form-item>
        <el-form-item label="子产品">
          <el-select v-model="form.sub_product" placeholder="（未指定）" clearable style="width:100%" @change="form.channel = []">
            <el-option v-for="sp in subProducts" :key="sp" :label="sp" :value="sp" />
          </el-select>
        </el-form-item>
        <el-form-item v-if="isApp" label="发版渠道">
          <el-select v-model="form.channel" multiple filterable allow-create default-first-option
                     placeholder="选择或手填渠道" style="width:100%">
            <el-option v-for="c in channelOptions(form.sub_product)" :key="c" :label="c" :value="c" />
          </el-select>
          <div class="form-hint">按所选子产品给出建议渠道，可多选，也可手动输入</div>
        </el-form-item>
        <el-form-item label="发版日期" required>
          <el-date-picker v-model="form.release_date" type="date" value-format="YYYY-MM-DD" style="width:100%" />
        </el-form-item>
        <el-form-item label="需求数"><el-input-number v-model="form.req_count" :min="0" :step="1" /></el-form-item>
        <el-form-item label="上线内容">
          <el-input v-model="form.content" type="textarea" :rows="6" placeholder="支持 Markdown：标题 / 列表 / 表格…" />
          <div class="form-hint">支持 Markdown，详情页会渲染展示</div>
        </el-form-item>
        <el-form-item label="备忘"><el-input v-model="form.memo" type="textarea" :rows="2" /></el-form-item>
      </el-form>
      <template #footer>
        <el-button :disabled="dialog.saving" @click="dialog.visible = false">取消</el-button>
        <el-button type="primary" :loading="dialog.saving" @click="submit">保存</el-button>
      </template>
    </el-dialog>
    <el-dialog v-if="productDialog.visible" v-model="productDialog.visible" title="新增产品" width="420px"
               :show-close="!productDialog.saving" :close-on-click-modal="!productDialog.saving" :close-on-press-escape="!productDialog.saving">
      <el-form label-width="80px" @submit.prevent="saveProduct">
        <el-form-item label="产品名称" required>
          <el-input v-model="productDialog.name" :disabled="productDialog.saving" maxlength="32" show-word-limit placeholder="请输入产品名称" />
        </el-form-item>
        <div class="form-hint">新增到当前项目，可用于筛选和登记发版。</div>
      </el-form>
      <template #footer>
        <el-button :disabled="productDialog.saving" @click="productDialog.visible = false">取消</el-button>
        <el-button type="primary" :loading="productDialog.saving" @click="saveProduct">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { withChartTheme, themeColor, useChartTheme } from '@/utils/theme'

import { ref, reactive, computed, onMounted, onBeforeUnmount, nextTick, watch } from 'vue'
import { useRoute } from 'vue-router'
import WorkspacePage from '@/components/WorkspacePage.vue'
import '@/styles/workspace-overlays.css'
import { ElMessage, ElMessageBox } from 'element-plus'
import * as echarts from 'echarts/core'
import { BarChart, LineChart } from 'echarts/charts'
import { GridComponent, TooltipComponent, LegendComponent } from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'
import { useAuthStore } from '@/store/auth'
import { useAppStore } from '@/store/app'
import { listReleases, listReleaseProducts, createReleaseProduct, releaseStats, releaseQuality, getRelease, createRelease, updateRelease, deleteRelease } from '@/api'
import { pickDefaultProjectId, setLastProjectId } from '@/utils/lastProject'
import { renderMarkdown } from '@/utils/markdown'

echarts.use([BarChart, LineChart, GridComponent, TooltipComponent, LegendComponent, CanvasRenderer])

// 发版渠道候选（仅 APP 端）：按子产品所属平台(iOS/Android)给建议值，登记时支持手填。
const CHANNELS_IOS = ['App Store', '内测']
const CHANNELS_ANDROID = ['官网', '自升级', '全渠道']

const route = useRoute()
const auth = useAuthStore()
const app = useAppStore()
const isAdmin = computed(() => auth.isPlatformAdmin)

const projects = ref([])
const pid = ref(null)
const subProduct = ref('')
const searchInput = ref('')
const keyword = ref('')
const rows = ref([])

// 当前项目平台类型 → 决定子产品枚举、是否显示渠道列（从已缓存的 projects 里按 pid 取）
const currentPlatform = computed(() => projects.value.find((p) => p.id === pid.value)?.platform_type || '')
const isApp = computed(() => currentPlatform.value === 'app')
const subProducts = ref([])
const productsLoading = ref(false), productsError = ref(false)
let productsVersion = 0
const productDialog = reactive({ visible: false, saving: false, projectId: null, name: '' })

async function loadProducts() {
  const version = ++productsVersion, project = pid.value
  subProducts.value = []; productsError.value = false; productsLoading.value = false
  if (!project) return
  productsLoading.value = true
  try {
    const data = await listReleaseProducts(project)
    if (!disposed && version === productsVersion) subProducts.value = data
  } catch { if (!disposed && version === productsVersion) productsError.value = true }
  finally { if (!disposed && version === productsVersion) productsLoading.value = false }
}
function openProduct() {
  if (!isAdmin.value || !pid.value) return
  Object.assign(productDialog, { visible: true, saving: false, projectId: pid.value, name: '' })
}
async function saveProduct() {
  if (!isAdmin.value || productDialog.saving) return
  const name = productDialog.name.trim()
  if (!name) { ElMessage.warning('请输入产品名称'); return }
  if (subProducts.value.includes(name)) { ElMessage.warning('该产品已存在'); return }
  productDialog.saving = true
  try {
    const product = await createReleaseProduct({ project_id: productDialog.projectId, name })
    if (!disposed && pid.value === product.project_id) {
      if (!subProducts.value.includes(product.name)) subProducts.value.push(product.name)
      subProduct.value = product.name
      productDialog.visible = false
      ElMessage.success('产品已新增')
      await reload()
    }
  } catch { /* 保存失败保留输入，接口负责权限和重名校验。 */ }
  finally { productDialog.saving = false }
}
// 渠道候选随所选子产品的平台(iOS/Android)联动；无法判断时给全部候选。手填仍可任意输入。
function channelOptions(sub) {
  if (sub && sub.includes('iOS')) return CHANNELS_IOS
  if (sub && sub.includes('Android')) return CHANNELS_ANDROID
  return [...CHANNELS_IOS, ...CHANNELS_ANDROID]
}
const loading = ref(false)
const listError = ref(false), statsError = ref(false), statsLoading = ref(false), qualityError = ref(false)
let listVersion = 0, statsVersion = 0, detailVersion = 0, disposed = false
const stats = reactive({ total_releases: 0, total_reqs: 0, this_month: 0, latest_date: null, trend: [] })

const page = ref(1)
const pageSize = ref(20)
const total = ref(0)

const chartEl = ref(null)
const activeView = ref('list')
watch(activeView, async value => {
  if (value !== 'overview') return
  await nextTick()
  if (!chart && chartEl.value) chart = echarts.init(chartEl.value)
  renderChart()
  onResize()
})
let chart = null

function plain(md) {
  if (!md) return '—'
  return String(md).replace(/[#*`>_-]/g, '').replace(/\s+/g, ' ').trim().slice(0, 120)
}

// 子产品标签配色：el-tag 预设色，同品牌成对（纳米=冷色 success/primary、360龙虾=暖色 warning/danger）。
// PC/APP 各 4 个；同一项目只展示其中一套，故颜色在两套间复用不冲突。
function spType(sp) {
  return {
    '纳米Work云端版': 'success', '纳米Work桌面版': 'primary',
    '360安全龙虾云端版': 'warning', '360安全龙虾WSL': 'danger',
    '纳米Work Android端': 'success', '纳米Work iOS端': 'primary',
    '360安全龙虾Android端': 'warning', '360安全龙虾iOS端': 'danger',
  }[sp] || 'info'
}

onMounted(async () => {
  window.addEventListener('resize', onResize)
  try { projects.value = await app.fetchProjects() } catch { projects.value = [] }
  if (disposed) return
  const project = projects.value.find(p => p.id === Number(route.query.project_id))
  pid.value = project?.id || pickDefaultProjectId(projects.value)
  if (pid.value) await Promise.all([reload(), loadProducts()])
  const release = rows.value.find(r => r.id === Number(route.query.release_id))
  if (!disposed && project?.id === pid.value && release) openDetail(release)
  if (!disposed) await loadStats()
})
onBeforeUnmount(() => { disposed = true; ++listVersion; ++statsVersion; ++detailVersion; window.removeEventListener('resize', onResize); chart?.dispose() })
function onResize() { chart?.resize() }

async function onProjectChange() {
  if (pid.value) setLastProjectId(pid.value)
  subProduct.value = ''
  ++statsVersion
  statsLoading.value = true
  quality.value = []
  chart?.clear()
  await Promise.all([reload(), loadProducts()])
  if (!disposed) await loadStats()
}

async function loadStats() {
  const version = ++statsVersion, project = pid.value
  statsLoading.value = true; statsError.value = false; qualityError.value = false
  quality.value = []; chart?.clear()
  try {
    const s = await releaseStats(project || undefined)
    if (disposed || version !== statsVersion) return
    Object.assign(stats, s)
    if (project) {
      try {
        const data = await releaseQuality(project)
        if (disposed || version !== statsVersion) return
        quality.value = data.items || []
      } catch { if (!disposed && version === statsVersion) qualityError.value = true }
    }
  } catch { if (!disposed && version === statsVersion) statsError.value = true }
  finally {
    if (!disposed && version === statsVersion) {
      statsLoading.value = false
      await nextTick()
      if (!disposed && version === statsVersion && !statsError.value) { renderChart(); onResize() }
    }
  }
}

// 版本质量档案(红黄绿记分卡)
const quality = ref([])
function rqRateColor(r) { return r >= 90 ? themeColor('--tech-success') : r >= 70 ? themeColor('--tech-warn') : themeColor('--tech-danger') }

function renderChart() {
  if (!chart) return
  const months = stats.trend.map((t) => t.month.slice(2))
  chart.setOption(withChartTheme({
    tooltip: { trigger: 'axis' },
    legend: { data: ['版本数', '需求数'], textStyle: { color: themeColor('--tech-muted') }, top: 0 },
    grid: { left: 40, right: 40, top: 30, bottom: 30 },
    xAxis: { type: 'category', data: months, axisLabel: { color: themeColor('--tech-muted') } },
    yAxis: [
      { type: 'value', name: '版本', axisLabel: { color: themeColor('--tech-muted') }, splitLine: { lineStyle: { color: themeColor('--tech-line') } } },
      { type: 'value', name: '需求', axisLabel: { color: themeColor('--tech-muted') }, splitLine: { show: false } },
    ],
    series: [
      { name: '版本数', type: 'bar', data: stats.trend.map((t) => t.releases), barWidth: '46%',
        itemStyle: { color: themeColor('--tech-chart-green'), borderRadius: [3, 3, 0, 0] } },
      { name: '需求数', type: 'line', yAxisIndex: 1, smooth: true, data: stats.trend.map((t) => t.reqs),
        lineStyle: { color: themeColor('--tech-chart-blue'), width: 2 }, itemStyle: { color: themeColor('--tech-chart-blue') } },
    ],
  }))
}

async function search() {
  keyword.value = searchInput.value.trim()
  await reload()
}
async function reload() { page.value = 1; await load() }
async function load() {
  const version = ++listVersion
  // Keep total while loading: clearing it makes el-pagination clamp page 2 back to page 1.
  listError.value = false; rows.value = []; loading.value = false
  if (!pid.value) { rows.value = []; total.value = 0; return }
  loading.value = true
  try {
    const { items, total: t } = await listReleases({
      project_id: pid.value, sub_product: subProduct.value || undefined,
      keyword: keyword.value || undefined,
      limit: pageSize.value, offset: (page.value - 1) * pageSize.value,
    })
    if (disposed || version !== listVersion) return
    rows.value = items || []
    total.value = t || 0
  } catch { if (!disposed && version === listVersion) listError.value = true }
  finally { if (!disposed && version === listVersion) loading.value = false }
}

const detail = reactive({ visible: false, row: null, id: null, version: '', loading: false, error: false })
async function openDetail(row) {
  detail.id = row.id; detail.version = row.version
  detail.visible = true
  await loadDetail()
}
async function loadDetail() {
  const version = ++detailVersion, id = detail.id
  detail.loading = true; detail.error = false; detail.row = null
  try {
    const data = await getRelease(id)
    if (!disposed && version === detailVersion) detail.row = data
  } catch { if (!disposed && version === detailVersion) detail.error = true }
  finally { if (!disposed && version === detailVersion) detail.loading = false }
}

const dialog = reactive({ visible: false, id: null, saving: false })
const deleting = ref(false)
const form = reactive({ version: '', sub_product: '', channel: [], release_date: '', req_count: 0, content: '', memo: '' })
function openCreate() {
  dialog.id = null
  Object.assign(form, { version: '', sub_product: subProduct.value || '', channel: [], release_date: new Date().toISOString().slice(0, 10), req_count: 0, content: '', memo: '' })
  dialog.visible = true
}
function openEdit(row) {
  dialog.id = row.id
  Object.assign(form, {
    version: row.version, sub_product: row.sub_product || '', channel: Array.isArray(row.channel) ? [...row.channel] : [],
    release_date: row.release_date, req_count: row.req_count || 0,
    content: row.content || '', memo: row.memo || '',
  })
  dialog.visible = true
}
async function submit() {
  if (dialog.saving || deleting.value) return
  if (!form.version.trim() || !form.release_date) { ElMessage.warning('版本号与发版日期必填'); return }
  dialog.saving = true
  try {
    if (dialog.id) await updateRelease(dialog.id, { ...form })
    else await createRelease({ ...form, project_id: pid.value })
    ElMessage.success('已保存')
    dialog.visible = false
    await loadStats()
    await load()
  } catch { /* 请求拦截器已提示；保存失败保留输入。 */ }
  finally { dialog.saving = false }
}
async function onDel(row) {
  if (deleting.value || dialog.saving) return
  deleting.value = true
  try {
    await ElMessageBox.confirm(`删除版本「${row.version}」？`, '确认', { type: 'warning', confirmButtonText: '确认删除', cancelButtonText: '取消' })
    await deleteRelease(row.id)
    ElMessage.success('已删除')
    await loadStats()
    await load()
  } catch { /* 用户取消或请求拦截器已提示。 */ }
  finally { deleting.value = false }
}

useChartTheme(renderChart)
</script>

<style scoped>
.release-notes { display: flex; flex-direction: column; gap: 16px; }
.board { color: var(--el-text-color-primary); }
.board-head { display: flex; justify-content: space-between; align-items: flex-start; margin-bottom: 18px; }
.board-title { display: flex; flex-direction: column; gap: 4px; }
.kicker { font-family: 'JetBrains Mono', ui-monospace, monospace; font-size: 12px; color: var(--tech-cyan); letter-spacing: 1px; }
.board-h1 { font-size: 22px; font-weight: 700; letter-spacing: .5px; }
.board-tools { display: flex; gap: 10px; align-items: center; }
.stat-row { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 14px; margin-bottom: 20px; }
.stat-card { background: var(--tech-panel); border: 1px solid var(--el-border-color-lighter); border-radius: var(--tech-radius); padding: 16px; }
.stat-num { font-family: 'JetBrains Mono', ui-monospace, monospace; font-size: 28px; font-weight: 700; color: var(--el-text-color-primary); line-height: 1.2; overflow-wrap: anywhere; }
.stat-num.sm { font-size: 18px; }
.stat-label { margin-top: 6px; font-size: 13px; color: var(--el-text-color-secondary); }
/* 版本质量档案:深色 board 内横排记分卡 */
.rq-row { display: flex; gap: 12px; overflow-x: auto; margin-top: 14px; padding-bottom: 4px; }
.rq-card { flex: 0 0 220px; background: var(--tech-panel); border: 1px solid var(--el-border-color-lighter);
  border-radius: var(--tech-radius); padding: 12px 14px; }
.rq-card.rq-red { border-color: var(--tech-danger); }
.rq-card.rq-yellow { border-color: var(--tech-warn); }
.rq-hd { display: flex; align-items: center; gap: 8px; }
.rq-light { width: 10px; height: 10px; border-radius: 50%; flex: none; }
.rq-light.green { background: var(--tech-success); box-shadow: 0 0 7px rgba(0,229,160,.7); }
.rq-light.yellow { background: var(--tech-warn); box-shadow: 0 0 7px rgba(232,162,61,.7); }
.rq-light.red { background: var(--tech-danger); box-shadow: 0 0 8px rgba(255,92,108,.8); animation: rq-breathe 1.4s ease-in-out infinite; }
.rq-ver { font-family: 'JetBrains Mono', monospace; font-weight: 700; font-size: 15px; color: var(--tech-muted);
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.rq-date { margin-left: auto; font-family: 'JetBrains Mono', monospace; font-size: 11px; color: var(--tech-muted); flex: none; }
.rq-mid { display: flex; align-items: center; gap: 12px; margin-top: 10px; }
.rq-ring { width: 46px; height: 46px; flex: none; }
.rq-rl { font-size: 11px; color: var(--tech-muted); line-height: 1.6; }
.rq-sub { font-family: 'JetBrains Mono', monospace; color: var(--tech-muted); }
.rq-scope { font-size: 10px; padding: 0 5px; border-radius: 3px; margin-left: 5px; vertical-align: 1px;
  border: 1px solid var(--tech-line); color: var(--tech-muted); }
.rq-scope.linked { border-color: var(--tech-success); color: var(--tech-success); }
.rq-ck { color: var(--tech-muted); }
.rq-ck.full { color: var(--tech-success); }
.rq-ft { display: flex; gap: 10px; margin-top: 10px; font-family: 'JetBrains Mono', monospace; font-size: 11px; }
.rq-bug { color: var(--tech-danger); }
.rq-iss { color: var(--tech-warn); }
.rq-bug.zero, .rq-iss.zero { color: var(--tech-muted); }
@keyframes rq-breathe { 50% { opacity: .35; } }
@media (prefers-reduced-motion: reduce) { .rq-light.red { animation: none; } }

.chart-wrap { background: var(--tech-panel); border-radius: var(--tech-radius); padding: 14px 12px 6px; }
.chart-title { font-size: 13px; color: var(--tech-muted); margin: 0 0 6px 8px; }
.chart { height: 260px; }
.board .rq-ver, .board .rq-ring { color: var(--el-text-color-primary); }
.board .rq-date, .board .rq-rl, .board .rq-sub, .board .rq-scope, .board .chart-title { color: var(--el-text-color-secondary); }
.board .rq-bug.zero, .board .rq-iss.zero { color: var(--el-text-color-secondary); }
.board .rq-scope.linked, .board .rq-ck.full { color: var(--el-color-success); }
.list-head { margin-bottom: 12px; }
@media (max-width: 700px) { .stat-row { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
.list-head { display: flex; justify-content: space-between; align-items: center; }
.list-head { gap: 12px; flex-wrap: wrap; }
.release-search { display: flex; align-items: center; gap: 8px; width: 360px; max-width: 100%; }
.release-search .el-input { flex: 1; min-width: 0; }
.sub-tabs { margin-bottom: 12px; display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }
.chan-tag { margin: 0 4px 2px 0; }
.dim { color: var(--tech-muted); font-weight: normal; font-size: 13px; }
.one-line { color: var(--tech-muted); font-size: 13px; }
.pager { display: flex; justify-content: flex-end; margin-top: 12px; }
.detail { font-size: 13px; color: var(--tech-fg); }
.detail .d-row { margin: 8px 0 2px; }
.detail .d-k { display: inline-block; min-width: 72px; color: var(--tech-muted); }
.detail .d-pre { background: var(--tech-panel-2); border-radius: 6px; padding: 8px 10px; white-space: pre-wrap; word-break: break-word; font-size: 12px; margin: 2px 0 0; }
.detail .d-empty { color: var(--tech-muted); font-size: 13px; }
.form-hint { color: var(--tech-muted); font-size: 12px; }
.md-body { font-size: 14px; line-height: 1.7; color: var(--tech-fg); background: var(--tech-panel-2); border-radius: 6px; padding: 10px 12px; }
.md-body :deep(h1) { font-size: 19px; }
.md-body :deep(h2) { font-size: 16px; }
.md-body :deep(h3) { font-size: 15px; }
.md-body :deep(h1), .md-body :deep(h2), .md-body :deep(h3) { margin: 10px 0 6px; font-weight: 600; }
.md-body :deep(ul), .md-body :deep(ol) { padding-left: 22px; margin: 6px 0; }
.md-body :deep(code) { background: var(--tech-panel-2); border-radius: 3px; padding: 1px 5px; font-family: ui-monospace, monospace; font-size: 13px; }
.md-body :deep(pre) { background: var(--tech-panel-2); border-radius: 6px; padding: 10px 12px; overflow: auto; }
.md-body :deep(table) { border-collapse: collapse; margin: 8px 0; }
.md-body :deep(th), .md-body :deep(td) { border: 1px solid var(--tech-line); padding: 5px 9px; }
.md-body :deep(a) { color: var(--tech-cyan); }
</style>
