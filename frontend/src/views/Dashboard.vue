<template>
  <WorkspacePage title="团队工作看板" class="board">
    <template #actions>
      <el-select v-if="projects.length" v-model="pid" aria-label="当前项目" filterable class="project" @change="selectProject">
        <el-option v-for="project in projects" :key="project.id" :label="project.name" :value="project.id" />
      </el-select>
      <WeeklyReportButton v-if="auth.user?.username === 'lixueyuan'" />
      <el-button :icon="Refresh" :loading="loading" @click="refresh">刷新</el-button>
    </template>
    <div v-if="loading && !board" class="surface pad"><el-skeleton :rows="6" animated /></div>
    <el-result v-else-if="error" icon="error" :title="error"><template #extra><el-button @click="refresh">重试</el-button></template></el-result>
    <el-empty v-else-if="!pid" description="暂无可查看的项目" />
    <template v-else-if="board">
      <div class="overview">
        <section class="snapshot">
          <header><h2>日常工作分布</h2><span class="context">{{ projectName }}</span></header>
          <div class="snapshot-body">
            <button class="ring" aria-label="查看全部进行中的功能测试" :style="{'--share': activeTasks.length ? '100%' : '0%'}"
              :class="{empty: !activeTasks.length}" @click="inspect('进行中的功能测试', activeTasks)">
              <span><strong>{{ activeTasks.length }}</strong><small>项功能测试</small></span>
            </button>
            <div class="breakdown">
              <button @click="inspect('进行中的功能测试', activeTasks)">
                <i class="task"></i><span>功能测试</span><b>{{ activeTasks.length }}</b>
              </button>
            </div>
          </div>
          <footer>
            <button @click="inspect('阻塞功能测试', blockedTasks)"><el-icon><Warning /></el-icon>阻塞 <b>{{ blockedTasks.length }}</b></button>
            <button @click="inspect('待分配功能测试', unassignedTasks)"><el-icon><User /></el-icon>待分配 <b>{{ unassignedTasks.length }}</b></button>
          </footer>
        </section>
        <ActivityTrend class="surface" :stats="summary" kind="task" @inspect="day => inspect(day.key + ' 功能测试完成动态', day.items, true)" />
      </div>

      <div class="team-grid">
        <section class="surface roster">
          <header class="card-head"><h2>成员工作分布</h2><small>功能测试 · {{ summary.people }} 位成员</small></header>
          <p v-if="!members.length" class="muted">当前项目暂无已启用成员</p>
          <div v-else class="roster-scroll">
            <button v-for="{ member: m, active, recent } in workloads" :key="memberKey(m)" class="person" :aria-label="'查看' + m.name + '的工作'"
              :aria-describedby="'task-counts-' + memberKey(m)" :aria-pressed="focusMember === m" @click="focus(m)">
              <span class="name">{{ m.name }}</span>
              <span class="track" :title="`功能测试：正在做 ${active} 项，近 7 天完成 ${recent} 项`">
                <i class="active" :style="{ width: active / peak * 100 + '%' }"></i>
                <i class="done" :style="{ width: recent / peak * 100 + '%' }"></i>
              </span>
              <b>{{ active + recent }}</b><el-icon><ArrowRight /></el-icon>
              <span class="legend" :id="'task-counts-' + memberKey(m)">
                <span><i class="active"></i>正在做 {{ active }}</span>
                <span><i class="done"></i>近 7 天完成 {{ recent }}</span>
              </span>
            </button>
          </div>
        </section>
        <section class="surface detail">
          <header class="card-head"><h2>{{ focusMember ? focusMember.name + '的工作动态' : '成员工作动态' }}</h2>
            <div v-if="focusMember" class="switch" aria-label="工作范围">
              <button v-for="tab in ['active','recent']" :key="tab" :aria-pressed="detailTab === tab" @click="detailTab = tab">
                {{ tab === 'active' ? '正在做' : '最近完成' }} {{ memberItems(focusMember, tab).length }}
              </button>
            </div>
          </header>
          <div v-if="focusMember" class="stream">
            <MemberActivityList :key="memberKey(focusMember) + detailTab" :items="memberItems(focusMember, detailTab)" :project-id="pid" :recent="detailTab === 'recent'" />
          </div>
          <p v-else class="muted">暂无成员动态</p>
        </section>
      </div>
      <section class="surface eval-zone" aria-labelledby="eval-zone-title">
        <header class="card-head eval-head">
          <div>
            <h2 id="eval-zone-title">对话测评专区</h2>
            <small>独立展示执行进度，不计入日常工作量</small>
          </div>
          <router-link :to="projectLink('/eval-tasks')">查看测评任务 ›</router-link>
        </header>
        <div class="eval-metrics">
          <button @click="inspect('进行中的对话测评', evalActive)">
            <span><i class="running"></i>进行中</span><strong>{{ evalCounts.running }}</strong>
          </button>
          <button @click="inspect('排队中的对话测评', evalQueued)">
            <span><i class="queued"></i>排队中</span><strong>{{ evalCounts.queued }}</strong>
          </button>
          <button @click="inspect('近 7 天完成的对话测评', evalRecent, true)">
            <span><i class="finished"></i>近 7 天完成</span><strong>{{ evalRecent.length }}</strong>
          </button>
          <button @click="inspect('对话测评异常记录', evalIssues, true)">
            <span><i class="issue"></i>异常</span><strong>{{ evalIssues.length }}</strong>
          </button>
        </div>
        <div v-if="evalActive.length" class="eval-list">
          <h3>当前执行</h3>
          <MemberActivityList :items="evalActive" :project-id="pid" />
        </div>
        <p v-else class="muted eval-empty">当前没有进行中的对话测评</p>
      </section>
      <section class="surface releases">
        <header class="card-head"><h2>最近发版</h2><router-link :to="projectLink('/releases')">全部记录 ›</router-link></header>
        <div v-if="board.releases.length" class="timeline">
          <router-link v-for="r in board.releases" :key="r.id" :to="projectLink('/releases', {release_id:r.id})">
            <time>{{ r.release_date }}</time><strong>{{ [r.sub_product, r.version].filter(Boolean).join(' · ') }}</strong><span>{{ r.content }}</span>
          </router-link>
        </div>
        <p v-else class="muted">该项目暂无发版记录</p>
      </section>
      <nav class="shortcuts" aria-label="团队工作入口">
        <router-link v-for="link in links" :key="link.name" :to="projectLink(link.path,link.query)"><el-icon><component :is="link.icon" /></el-icon>{{ link.name }}</router-link>
        <router-link to="/device-board"><el-icon><Monitor /></el-icon>设备看板</router-link>
      </nav>
    </template>
    <el-drawer :model-value="!!drill" :title="drill?.title" size="min(520px, 100vw)" @close="drill = null">
      <template v-if="drill">
        <MemberActivityList v-if="drill.items.length" :items="drill.items" :recent="drill.recent" :project-id="pid" />
        <el-empty v-else description="该范围暂无工作记录" />
      </template>
    </el-drawer>
  </WorkspacePage>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { Refresh, ArrowRight, Warning, User, List, Monitor, Notebook } from '@element-plus/icons-vue'
import WorkspacePage from '@/components/WorkspacePage.vue'
import MemberActivityList from '@/components/MemberActivityList.vue'
import WeeklyReportButton from '@/components/WeeklyReportButton.vue'
import { useAuthStore } from '@/store/auth'
import ActivityTrend from '@/components/ActivityTrend.vue'
import { summarizeActivity } from '@/utils/teamActivityChart'
import { teamActivity } from '@/api'
import { useAppStore } from '@/store/app'
import { pickDefaultProjectId } from '@/utils/lastProject'

const auth = useAuthStore()
const app = useAppStore()
const projects = ref([]), pid = ref(null), board = ref(null)
const loading = ref(true), error = ref('')
const selected = ref(null), detailTab = ref('active'), drill = ref(null)
const summary = computed(() => summarizeActivity(board.value))
const members = computed(() => board.value?.members || [])
const memberItems = (member, scope) => (member?.[scope] || []).filter(item => item.kind === 'task')
const allActivityItems = scope => {
  const sources = board.value?.other_activity ? [...members.value, board.value.other_activity] : members.value
  const items = new Map()
  for (const source of sources) {
    for (const item of source[scope] || []) items.set(item.kind + item.id, item)
  }
  return [...items.values()]
}
const activeTasks = computed(() => summary.value.active.filter(item => item.kind === 'task'))
const blockedTasks = computed(() => summary.value.blocked.filter(item => item.kind === 'task'))
const unassignedTasks = computed(() => summary.value.unassigned.filter(item => item.kind === 'task'))
const evalActive = computed(() => summary.value.active.filter(item => item.kind === 'eval'))
const evalRecent = computed(() => allActivityItems('recent').filter(item => item.kind === 'eval'))
const evalIssues = computed(() => [...evalActive.value, ...evalRecent.value].filter(item => /失败|取消/.test(item.note || '') || item.status === '失败' || item.status === '已取消'))
const evalQueued = computed(() => evalActive.value.filter(item => item.status === '排队中'))
const evalCounts = computed(() => ({
  running: evalActive.value.filter(item => item.status !== '排队中').length,
  queued: evalQueued.value.length,
}))
const workloads = computed(() => members.value.map(member => ({
  member,
  active: memberItems(member, 'active').length,
  recent: memberItems(member, 'recent').length,
})))
const peak = computed(() => Math.max(1, ...workloads.value.map(row => row.active + row.recent)))
const memberKey = member => String(member.user_id ?? 'unassigned')
const focusMember = computed(() => members.value.find(m => memberKey(m) === selected.value) || members.value[0])
const projectName = computed(() => projects.value.find(p => p.id === pid.value)?.name)
const links = [
  { path: '/tasks', name: '任务分配', icon: List }, { path: '/eval-tasks', name: '对话测评', icon: Monitor },
  { path: '/tasks', name: '任务日报', icon: Notebook, query: { digest: 'open' } },
]
function focus(member) {
  selected.value = memberKey(member)
  detailTab.value = memberItems(member, 'active').length || !memberItems(member, 'recent').length ? 'active' : 'recent'
}
function inspect(title, items, recent = false) {
  drill.value = { title, items, recent }
}
let generation = 0
const projectLink = (path, extra = {}) => ({ path, query: { project_id: pid.value, ...extra } })

function selectProject() {
  app.setLastProject(pid.value)
  selected.value = null
  detailTab.value = 'active'
  drill.value = null
  board.value = null
  refresh()
}

async function refresh() {
  const request = ++generation
  loading.value = true
  error.value = ''
  try {
    if (!projects.value.length) {
      const list = await app.fetchProjects()
      if (request !== generation) return
      projects.value = list
      pid.value = pickDefaultProjectId(list)
    }
    if (!pid.value) return
    const result = await teamActivity(pid.value)
    if (request === generation) {
      board.value = result
      if (focusMember.value && !members.value.some(m => memberKey(m) === selected.value)) focus(focusMember.value)
    }
  } catch {
    if (request === generation) error.value = projects.value.length ? '团队工作动态加载失败' : '项目列表加载失败'
  } finally {
    if (request === generation) loading.value = false
  }
}
onMounted(refresh)
onBeforeUnmount(() => { generation++ })
</script>

<style scoped>
.board { --board-task:#5085f2; --board-eval:#25b6a7; --board-num:"Inter", ui-sans-serif, system-ui, sans-serif; color:var(--tech-fg); }
.board :deep(.workspace-heading h1) { font-size:24px; font-weight:700; letter-spacing:-.6px; }
.board :deep(.workspace-toolbar) { margin-bottom:18px; }
.project { width:210px; }
h2 { margin:0; font-size:16px; line-height:1.4; }
button { cursor:pointer; font:inherit; }
button:focus-visible, a:focus-visible { outline:2px solid var(--board-task); outline-offset:2px; }
a { color:var(--tech-action); text-decoration:none; }
a:hover { text-decoration:underline; }
.overview,.team-grid { display:grid; gap:16px; margin-bottom:16px; }
.overview { grid-template-columns:minmax(300px,.85fr) minmax(0,1.45fr); }
.team-grid { grid-template-columns:minmax(290px,1fr) minmax(0,1.3fr); }
.surface,.snapshot { border-radius:16px; }
.surface { background:var(--tech-panel); border:1px solid var(--tech-line); box-shadow:var(--tech-shadow); min-width:0; }
.pad,.roster,.detail,.releases { padding:20px 22px; }
.snapshot { background:radial-gradient(ellipse at top right,#204a62 0%,transparent 63%),#192d47; color:#f5faff; padding:20px 24px 0; display:flex; flex-direction:column; justify-content:space-between; }
.snapshot header,.card-head,.snapshot footer,.shortcuts { display:flex; align-items:center; justify-content:space-between; gap:12px; }
.context { color:#b7cfdf; font-size:12px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.snapshot h2 { white-space:nowrap; }
.snapshot-body { display:flex; align-items:center; gap:clamp(18px,2.7vw,54px); padding:14px 0; }
.ring { width:105px; height:105px; flex:none; border:0; border-radius:50%; padding:8px; background:conic-gradient(from -90deg,#749eff var(--share),#4dd6bd var(--share)); }
.ring.empty { background:#42566a; }
.ring span { background:#1c334c; border-radius:50%; width:100%; height:100%; display:flex; flex-direction:column; align-items:center; justify-content:center; color:white; }
.ring strong { font:650 34px/1.05 var(--board-num); letter-spacing:-1.5px; }
.ring small { color:#bfd0df; font-size:11px; margin-top:4px; }
.breakdown { flex:1; display:grid; gap:12px; }
.breakdown button,.snapshot footer button { padding:0; border:0; background:transparent; display:flex; align-items:center; gap:8px; color:#e2edfa; }
.breakdown button { width:100%; font-size:13px; }
.breakdown b { margin-left:auto; font:600 19px var(--board-num); }
.breakdown i,.legend i { display:inline-block; width:9px; height:9px; border-radius:3px; flex:none; }
.breakdown .task { background:#749eff; }
.breakdown .eval { background:#4dd6bd; }
.snapshot footer { border-top:1px solid #ffffff2b; justify-content:flex-start; padding:11px 0; gap:26px; }
.snapshot footer button { font-size:12px; }
.snapshot footer svg { color:#f9c57c; }
.eval-zone { padding:20px 22px; margin-bottom:16px; border-color:#8bcfc5; background:linear-gradient(115deg,var(--tech-panel),color-mix(in srgb,var(--tech-cyan-bg) 28%,var(--tech-panel))); }
.eval-head { align-items:flex-start; }
.eval-head h2 { color:var(--tech-cyan); }
.eval-head small { display:block; margin-top:4px; color:var(--tech-muted); font-size:12px; }
.eval-metrics { display:grid; grid-template-columns:repeat(4,minmax(120px,1fr)); gap:10px; margin-top:16px; }
.eval-metrics button { border:1px solid var(--tech-line); border-radius:10px; padding:12px 14px; background:var(--tech-panel); color:var(--tech-text); display:flex; align-items:center; justify-content:space-between; gap:10px; text-align:left; }
.eval-metrics button:hover,.eval-metrics button:focus-visible { border-color:var(--tech-cyan); background:var(--tech-panel-2); }
.eval-metrics span { display:flex; align-items:center; gap:7px; color:var(--tech-muted); font-size:12px; }
.eval-metrics i { display:inline-block; width:8px; height:8px; border-radius:50%; }
.eval-metrics .running { background:#4dd6bd; }.eval-metrics .queued { background:#f2b66d; }.eval-metrics .finished { background:#749eff; }.eval-metrics .issue { background:#ed7676; }
.eval-metrics strong { color:var(--tech-fg); font:650 21px/1 var(--board-num); }
.eval-list { margin-top:18px; padding-top:16px; border-top:1px solid var(--tech-line); }
.eval-list h3 { margin:0 0 10px; font-size:13px; color:var(--tech-muted); font-weight:600; }
.eval-list :deep(li) { border-left-color:var(--tech-cyan); }
.eval-empty { margin:18px 0 2px; }
.card-head small,.legend,.muted { color:var(--tech-muted); font-size:12px; }
.legend,.legend span,.shortcuts a { display:flex; align-items:center; }
.legend { grid-column:2 / -1; flex-wrap:wrap; gap:4px 14px; }
.legend span,.shortcuts a { gap:6px; }
.active { background:var(--board-task); }
.done { background:var(--board-eval); }
.roster-scroll { margin-top:12px; max-height:240px; overflow-y:auto; }
.person { width:100%; border:0; border-radius:7px; padding:9px 8px; background:transparent; color:var(--tech-text); display:grid; align-items:center; grid-template-columns:minmax(50px,22%) 1fr 30px 12px; gap:8px; }
.person[aria-pressed=true],.person:hover { background:var(--tech-panel-2); }
.recent-counts { display:flex; gap:8px; margin-bottom:12px; }
.name { text-align:left; font-size:13px; overflow:hidden; white-space:nowrap; text-overflow:ellipsis; }
.track { display:flex; height:9px; border-radius:6px; overflow:hidden; background:var(--tech-line); }
.track i { height:100%; }
.person b { font:600 13px var(--board-num); text-align:right; }
.person .el-icon { color:var(--tech-muted); font-size:11px; }
.switch { display:flex; padding:3px; background:var(--tech-panel-2); border-radius:8px; }
.switch button { background:transparent; color:var(--tech-muted); font-size:12px; border:0; border-radius:6px; padding:5px 8px; white-space:nowrap; }
.switch button[aria-pressed=true] { background:var(--tech-panel); color:var(--tech-action); box-shadow:0 1px 4px #142c4719; font-weight:600; }
.stream { padding-top:15px; max-height:237px; overflow:auto; }
.stream :deep(ul) { gap:0; }
.stream :deep(li) { border-left:3px solid var(--board-task); margin:4px 0 14px; padding-left:12px; }
.stream :deep(li.eval) { border-color:var(--board-eval); }
.stream :deep(.item-head a) { font-size:14px; }
.releases .card-head a,.shortcuts a { font-size:13px; }
.timeline { margin-top:14px; display:grid; grid-template-columns:repeat(auto-fit,minmax(175px,1fr)); gap:16px; }
.timeline a { display:grid; gap:4px; position:relative; padding:0 0 0 14px; min-width:0; color:var(--tech-fg); border-left:2px solid var(--tech-line-strong); }
.timeline a:first-child { border-color:var(--board-eval); }
.timeline time,.timeline span { color:var(--tech-muted); font-size:12px; }
.timeline strong { font-size:14px; }
.timeline span { white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
.shortcuts { flex-wrap:wrap; justify-content:flex-end; margin:14px 0; gap:18px; }
@media(min-width:1600px) { .snapshot-body {gap:46px}.ring {width:116px;height:116px}.roster,.detail {min-height:230px} }
@media(max-width:990px) { .overview,.team-grid {grid-template-columns:1fr 1fr}.snapshot,.roster,.detail,.releases {padding-left:16px;padding-right:16px}.detail .card-head{align-items:flex-start;flex-wrap:wrap} }
@media(max-width:760px) { .overview,.team-grid {grid-template-columns:1fr;gap:12px;margin-bottom:12px}.snapshot-body{gap:28px}.snapshot{padding-top:16px}.ring{width:88px;height:88px}.shortcuts{justify-content:flex-start}.project{width:min(210px,66vw)}.eval-zone{padding:16px}.eval-metrics{grid-template-columns:repeat(2,minmax(0,1fr));gap:8px}.eval-metrics button{padding:10px}.eval-head{align-items:flex-start;flex-wrap:wrap} }
</style>
