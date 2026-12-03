<template>
  <WorkspacePage title="工作台">
    <template #actions>
      <el-select v-if="projects.length" v-model="pid" aria-label="当前项目" filterable style="width:220px" @change="selectProject">
        <el-option v-for="project in projects" :key="project.id" :label="project.name" :value="project.id" />
      </el-select>
      <el-button :icon="Refresh" :loading="loading" @click="refresh">刷新</el-button>
    </template>

    <div v-if="loading && !board" class="panel"><el-skeleton :rows="5" animated /></div>
    <el-result v-else-if="error" icon="error" :title="error"><template #extra><el-button @click="refresh">重试</el-button></template></el-result>
    <el-empty v-else-if="!pid" description="暂无可查看的项目" />
    <template v-else-if="board">
      <section class="panel">
        <header class="section-head">
          <h2>团队工作动态</h2>
          <nav aria-label="团队工作入口">
            <router-link :to="projectLink('/tasks')">任务分配</router-link>
            <router-link :to="projectLink('/eval-tasks')">对话测评</router-link>
            <router-link :to="projectLink('/tasks', { digest: 'open' })">任务日报</router-link>
          </nav>
        </header>
        <el-empty v-if="!board.members.length" description="当前项目暂无成员和工作记录" />
        <table v-else class="activities">
          <thead><tr><th scope="col">成员</th><th scope="col">正在做</th><th scope="col">最近完成 · 近 7 天</th></tr></thead>
          <tbody>
            <tr v-for="member in board.members" :key="member.user_id ?? 'unassigned'">
              <th scope="row">{{ member.name }}</th>
              <td><span class="mobile-label">正在做</span><MemberActivityList :items="member.active" :project-id="pid" /></td>
              <td><span class="mobile-label">最近完成 · 近 7 天</span><MemberActivityList :items="member.recent" :project-id="pid" recent /></td>
            </tr>
          </tbody>
        </table>
      </section>

      <section class="panel releases">
        <header class="section-head"><h2>最近发版</h2><router-link :to="projectLink('/releases')">全部发版记录</router-link></header>
        <p v-if="!board.releases.length" class="muted">该项目暂无发版记录</p>
        <ul v-else>
          <li v-for="release in board.releases" :key="release.id">
            <time>{{ release.release_date }}</time>
            <div>
              <router-link :to="projectLink('/releases', { release_id: release.id })">{{ [release.sub_product, release.version].filter(Boolean).join(' · ') }}</router-link>
              <p v-if="release.content">{{ release.content }}</p>
            </div>
          </li>
        </ul>
      </section>
    </template>
  </WorkspacePage>
</template>

<script setup>
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { Refresh } from '@element-plus/icons-vue'
import WorkspacePage from '@/components/WorkspacePage.vue'
import MemberActivityList from '@/components/MemberActivityList.vue'
import { teamActivity } from '@/api'
import { useAppStore } from '@/store/app'
import { pickDefaultProjectId } from '@/utils/lastProject'

const app = useAppStore()
const projects = ref([]), pid = ref(null), board = ref(null)
const loading = ref(true), error = ref('')
let generation = 0
const projectLink = (path, extra = {}) => ({ path, query: { project_id: pid.value, ...extra } })

function selectProject() {
  app.setLastProject(pid.value)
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
    if (request === generation) board.value = result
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
.panel { margin:16px 0; padding:20px; border:1px solid var(--tech-line); border-radius:var(--tech-radius); background:var(--tech-panel); color:var(--tech-fg); }
.section-head, nav { display:flex; gap:10px 16px; flex-wrap:wrap; align-items:center; }
.section-head { justify-content:space-between; margin-bottom:16px; }
h2 { margin:0; font-size:17px; }
a { font-size:13px; color:var(--el-color-primary); text-decoration:none; }
a:hover { text-decoration:underline; }
.activities { border-collapse:collapse; width:100%; table-layout:fixed; font-size:14px; }
.activities th, .activities td { text-align:left; vertical-align:top; padding:14px 12px; overflow-wrap:anywhere; }
.activities thead th { font-size:12px; color:var(--tech-muted); background:var(--tech-panel-2); }
.activities thead th:first-child { width:16%; }
.activities tbody tr + tr { border-top:1px solid var(--tech-line); }
.mobile-label { display:none; }
.releases ul { list-style:none; margin:0; padding:0; }
.releases li { display:flex; gap:16px; align-items:baseline; padding:8px 0; }
.releases time, .muted, .releases p { color:var(--tech-muted); font-size:13px; }
.releases time { flex-shrink:0; }
.releases li div { min-width:0; }
.releases li p { margin:4px 0 0; overflow:hidden; white-space:nowrap; text-overflow:ellipsis; }
@media(max-width:700px) {
  .panel { padding:14px; }
  .activities, .activities tbody, .activities tr, .activities th, .activities td { display:block; width:auto; }
  .activities thead { display:none; }
  .activities tbody tr { padding:10px 0; }
  .activities tbody th, .activities td { padding:4px 0; }
  .mobile-label { display:block; font-size:12px; font-weight:600; color:var(--tech-muted); margin:4px 0; }
}
</style>
