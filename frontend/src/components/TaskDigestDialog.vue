<template>
  <el-dialog :model-value="true" :title="readOnly ? '查看任务日报' : '编写任务日报'" width="min(920px, 96vw)" :before-close="close" :close-on-click-modal="false">
    <div class="digest-toolbar">
      <span>来源 {{ draft.task_ids.length }} 个任务 · {{ draft.filter_summary }}</span>
      <el-button size="small" :disabled="loading" @click="showHistory">已保存日报</el-button>
    </div>
    <el-alert v-if="error" :title="error" type="error" :closable="false"><el-button link @click="generate">重新生成</el-button></el-alert>
    <el-alert v-if="readOnly && draft.id" :title="`提交人：${draft.author_name || '—'}，当前为只读查看`" type="info" :closable="false" />
    <div v-if="loading"><p class="generation-status">{{ generationStatus }}</p><el-skeleton :rows="8" animated /></div>
    <el-form v-else label-width="72px">
      <el-form-item label="日报日期"><el-date-picker v-model="draft.report_date" :disabled="readOnly" type="date" value-format="YYYY-MM-DD" :clearable="false" /></el-form-item>
      <el-form-item label="标题"><el-input v-model="draft.title" :readonly="readOnly" maxlength="255" /></el-form-item>
      <el-tabs v-model="tab">
        <el-tab-pane v-if="!readOnly" label="编写" name="edit"><el-input v-model="draft.content" type="textarea" :rows="18" maxlength="60000" aria-label="日报正文" placeholder="根据当前筛选任务生成，可继续补充和修改" /></el-tab-pane>
        <el-tab-pane label="预览" name="preview"><div class="md-body digest-preview" v-html="renderMarkdown(draft.content)" /></el-tab-pane>
      </el-tabs>
    </el-form>
    <div v-if="currentPublication && draft.project_html_path" class="digest-share">
      <el-link :href="draft.project_html_path" target="_blank" rel="noopener noreferrer" type="primary">打开项目内 HTML 日报</el-link>
      <span class="share-note">仅项目成员可查看</span>
    </div>
    <div v-if="shareUrl" class="digest-share">
      <span>在线 HTML：</span><el-link :href="shareUrl" target="_blank" rel="noopener noreferrer" type="primary">{{ shareUrl }}</el-link>
      <el-button v-if="workShareUrl" size="small" :disabled="publishing" @click="copyShareUrl">复制分享链接</el-button>
      <el-button size="small" :loading="copying" :disabled="manualIncomplete || publishing" @click="copyLink">{{ copying ? '正在整理发布文案' : '复制发布内容' }}</el-button>
      <span class="share-note">{{ workShareUrl ? '纳米 Work 文件分享' : officialUrl ? '官方 HTML 直链' : platformUrl ? '平台固定短链' : '公开短链' }}</span>
    </div>
    <div v-if="workShareUrl && officialUrl" class="digest-share">
      <el-link :href="officialUrl" target="_blank" rel="noopener noreferrer" type="primary">备用 HTML 直链</el-link>
    </div>
    <div v-if="platformUrl && platformUrl !== shareUrl" class="digest-share">
      <el-link :href="platformUrl" target="_blank" rel="noopener noreferrer" type="primary">平台备用短链</el-link>
    </div>
    <div v-if="shareUrl && draft.manual_url" class="digest-share">
      <span>使用说明和相关案例详见</span>
      <el-link :href="draft.manual_url" target="_blank" rel="noopener noreferrer" type="primary">{{ draft.manual_url }}</el-link>
    </div>
    <el-alert v-if="shareUrl && manualIncomplete" class="shortlink-warning" type="warning" :closable="false"
      :title="draft.manual_error || '手册短链尚未生成，请稍后重试。'" />
    <div v-if="draft.share_path && !currentPublication" class="share-note">正文已修改，请重新发布 HTML 生成新链接。</div>
    <el-alert v-if="currentPublication && !shareUrl" class="shortlink-warning" type="warning" :closable="false" title="公开 HTML 暂不可用。可先打开项目内 HTML 日报，稍后重试公开链接。" />
    <template #footer>
      <span v-if="savedAt" class="saved-at">已保存 {{ savedAt }}</span>
      <el-button :disabled="publishing" @click="close">关闭</el-button>
      <el-button :disabled="!draft.content || loading" @click="exportDraft('md')">导出 Markdown</el-button>
      <el-button :disabled="!draft.content || loading" @click="exportDraft('txt')">导出文本</el-button>
      <el-button v-if="!readOnly" type="success" :disabled="loading || saving || !draft.content" :loading="publishing" @click="publish">{{ currentPublication && (!shareUrl || manualIncomplete) ? '重试发布' : currentPublication && officialUrl && !workShareUrl ? '重试生成分享链接' : '发布 HTML 报告' }}</el-button>
      <el-button v-if="!readOnly" type="primary" :disabled="loading || publishing || !draft.content" :loading="saving" @click="save">保存日报</el-button>
    </template>
    <el-dialog :model-value="summaryVisible" title="版本发布内容小结" width="min(680px, 92vw)" append-to-body @update:model-value="closeSummary">
      <el-input :model-value="summaryText" type="textarea" readonly :rows="12" aria-label="版本发布内容小结" />
      <p v-if="copying" role="status">正在整理精简文案…</p>
      <el-alert v-if="manualIncomplete" :title="draft.manual_error || '功能手册链接待重试，暂不能复制完整发布内容。'" type="warning" :closable="false" />
      <template #footer>
        <el-button @click="closeSummary">关闭</el-button>
        <el-button type="primary" :disabled="copying || manualIncomplete || !summaryText" @click="copyText(summaryText, '发布内容已复制')">复制发布内容</el-button>
      </template>
    </el-dialog>
    <el-dialog :model-value="!!manualCopy" title="手动复制发布内容" width="min(560px, 92vw)" append-to-body @close="manualCopy = ''">
      <el-input :model-value="manualCopy" type="textarea" readonly :rows="9" @focus="$event.target.select()" />
    </el-dialog>
    <el-dialog v-model="historyVisible" title="项目历史日报" width="min(720px, 92vw)" append-to-body>
      <el-alert v-if="historyError" title="历史日报加载失败" type="error" :closable="false"><el-button link @click="showHistory">重试</el-button></el-alert>
      <el-table :data="history" v-loading="historyLoading" empty-text="还没有保存的日报">
        <el-table-column prop="report_date" label="日期" width="120" />
        <el-table-column prop="author_name" label="提交人" width="120" />
        <el-table-column prop="title" label="标题" min-width="200" />
        <el-table-column label="操作" width="80"><template #default="{row}"><el-button link type="primary" @click="restore(row)">打开</el-button></template></el-table-column>
      </el-table>
    </el-dialog>
  </el-dialog>
</template>
<script setup>
import { reactive, ref, computed, onMounted, onBeforeUnmount } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { generateTaskDigest, saveTaskDigest, listTaskDigests, publishTaskDigest, getDigestReleaseCopy } from '@/api/taskLedger'
import { digestShareText, downloadText } from '@/utils/taskLedger'
import { renderMarkdown } from '@/utils/markdown'
import { useAuthStore } from '@/store/auth'
const props = defineProps({ context: { type: Object, required: true } })
const emit = defineEmits(['close'])
const draft = reactive({ id: null, ...props.context, task_ids: [...props.context.task_ids], title: '', content: '' })
const auth = useAuthStore()
const readOnly = computed(() => {
  const role = auth.roleIn(props.context.project_id)
  return role !== 'admin' && (role !== 'member' || (!!draft.id && draft.author_id !== auth.user?.id))
})
let copyController, generationController
let disposed = false
const copying = ref(false)
const generationStatus = ref('正在准备总结…')
onBeforeUnmount(() => { disposed = true; copyController?.abort(); generationController?.abort() })
const publishing = ref(false), publishedSnapshot = ref('')
const loading = ref(false), saving = ref(false), error = ref(''), savedAt = ref(''), tab = ref('edit')
const history = ref([]), historyVisible = ref(false), historyLoading = ref(false), historyError = ref(false)
let savedSnapshot = ''
const snapshot = () => JSON.stringify([draft.title, draft.content, draft.report_date])
const currentPublication = computed(() => snapshot() === publishedSnapshot.value)
const officialUrl = computed(() => {
  if (!currentPublication.value || draft.share_hosting !== 'nami') return ''
  const direct = draft.verified_direct_url || (draft.share_link_type === 'direct' && draft.share_path)
  return /^https:\/\/ns\.chat\.360\.cn\/zhaomi-so\/client-up\/[A-Za-z0-9_-]+\/index\.html$/.test(direct) ? direct : ''
})
const platformUrl = computed(() => currentPublication.value && /^\/s\/[A-Za-z0-9_-]{16}$/.test(draft.public_short_path || '')
  ? new URL(draft.public_short_path, window.location.origin).href : '')
const workShareUrl = computed(() => currentPublication.value && draft.share_hosting === 'nami' &&
  draft.share_link_type === 'work_share' && /^https:\/\/work\.n\.cn\/sharefile\/[pt][0-9a-f]{20}$/.test(draft.share_path)
  ? draft.share_path : '')
const shareUrl = computed(() => workShareUrl.value || officialUrl.value || platformUrl.value ||
  (currentPublication.value && draft.share_link_type === 'short' ? draft.share_path : ''))
const manualIncomplete = computed(() => ['failed', 'pending'].includes(draft.manual_status))
const manualCopy = ref('')
const summaryVisible = ref(false), summaryText = ref('')
function closeSummary() {
  summaryVisible.value = false
  copyController?.abort()
}
function copyLink() {
  if (manualIncomplete.value || copying.value) return
  return prepareReleaseContent(false)
}
async function prepareReleaseContent(preview) {
  if (!shareUrl.value || publishing.value || disposed) return
  const url = shareUrl.value, path = draft.project_html_path, original = snapshot()
  const code = /^\/d\/([A-Za-z0-9_-]+)$/.exec(path || '')?.[1]
  const content = { ...draft, manual_url: manualIncomplete.value ? null : draft.manual_url }
  const controller = new AbortController()
  copyController?.abort()
  copyController = controller
  if (preview) {
    summaryText.value = content.release_highlights != null ? digestShareText(content, url) : ''
    summaryVisible.value = true
  }
  copying.value = true
  try {
    let highlights = content.release_highlights
    if (highlights == null && code) {
      try { highlights = await getDigestReleaseCopy(code, controller.signal) }
      catch {
        if (!controller.signal.aborted) ElMessage.warning('版本亮点暂时无法读取，请重新打开后重试')
        return
      }
    }
    if (controller.signal.aborted || snapshot() !== original || url !== shareUrl.value ||
        path !== draft.project_html_path || publishing.value) return
    const text = digestShareText(content, url, highlights)
    if (preview) summaryText.value = text
    else if (!manualIncomplete.value) await copyText(text, '发布内容已复制')
  } finally {
    if (copyController === controller) copying.value = false
  }
}
async function copyShareUrl() {
  if (workShareUrl.value && !publishing.value) await copyText(workShareUrl.value, '分享链接已复制')
}
async function copyText(text, message) {
  try {
    await navigator.clipboard.writeText(text)
    ElMessage.success(message)
  } catch {
    if (summaryVisible.value) ElMessage.warning('请选中小结文字后手动复制')
    else manualCopy.value = text
  }
}
async function publish() {
  if (readOnly.value || publishing.value) return
  if (!draft.title.trim() || !draft.content.trim() || !draft.report_date) { ElMessage.warning('请填写日期、标题和正文'); return }
  closeSummary()
  publishing.value = true
  const data = { ...draft }
  const requestedSnapshot = snapshot()
  try {
    const result = await publishTaskDigest(data, id => {
      draft.id = id
      if (draft.author_id == null) draft.author_id = auth.user?.id
    })
    draft.release_highlights = result.release_highlights
    draft.verified_direct_url = result.verified_direct_url
    draft.public_short_path = result.public_short_path
    draft.project_html_path = result.project_html_path
    draft.id = result.id; draft.share_path = result.share_path; draft.share_hosting = result.share_hosting; draft.share_link_type = result.share_link_type
    draft.manual_url = result.manual_url; draft.manual_status = result.manual_status; draft.manual_error = result.manual_error
    draft.author_id = result.author_id; draft.author_name = result.author_name
    publishedSnapshot.value = requestedSnapshot; savedSnapshot = requestedSnapshot
    savedAt.value = new Date().toLocaleTimeString()
    if (!result.share_path) ElMessage.warning('日报已保存，公开 HTML 暂不可用')
    else if (manualIncomplete.value) ElMessage.warning('日报已保存，功能手册短链待重试')
    else if (result.share_link_type === 'work_share') ElMessage.success('日报分享链接已生成')
    else if (result.share_link_type === 'direct') ElMessage.warning('分享链接暂不可用，可复制官方 HTML 直链')
    else ElMessage.success('HTML 报告已发布')
  } catch (err) {
    ElMessage.error(err.response?.data?.msg || err.message || '版本发布失败，请重试')
    return
  } finally { publishing.value = false }
  if (currentPublication.value) await prepareReleaseContent(true)
}
async function allowDiscard() {
  if (!draft.content || snapshot() === savedSnapshot) return true
  try { await ElMessageBox.confirm('当前日报有未保存的内容，是否放弃这些修改？', '未保存的日报', { confirmButtonText: '放弃修改', cancelButtonText: '继续编写' }); return true } catch { return false }
}
async function close() { if (!saving.value && !publishing.value && await allowDiscard()) emit('close') }
async function generate() {
  loading.value = true; error.value = ''; generationStatus.value = '正在准备总结…'
  generationController?.abort(); generationController = new AbortController()
  try {
    Object.assign(draft, await generateTaskDigest(props.context, { signal: generationController.signal, onTick: job => {
      generationStatus.value = job.status === 'pending' ? `正在排队总结（前方 ${job.queue_position} 个任务）` : job.progress?.units?.[0]?.note || '正在总结任务进展、风险和下一步安排…'
    } }))
  } catch (err) { error.value = err.response?.data?.msg || err.message || '日报生成失败，请重试' }
  finally { loading.value = false }
}
async function save() {
  if (readOnly.value) return
  if (!draft.title.trim() || !draft.content.trim() || !draft.report_date) { ElMessage.warning('请填写日期、标题和正文'); return }
  saving.value = true
  try {
    const result = await saveTaskDigest(draft)
    Object.assign(draft, result); savedSnapshot = snapshot(); savedAt.value = new Date().toLocaleTimeString()
    ElMessage.success('日报已保存')
  } finally { saving.value = false }
}
function exportDraft(ext) {
  downloadText(draft.content, `${draft.title || '测试日报'}.${ext}`, ext === 'md' ? 'text/markdown;charset=utf-8' : undefined)
}
async function showHistory() {
  if (loading.value || publishing.value || saving.value) return
  historyVisible.value = true; historyLoading.value = true; historyError.value = false
  try { history.value = await listTaskDigests(props.context.project_id) }
  catch { historyError.value = true }
  finally { historyLoading.value = false }
}
async function restore(row) {
  if (!await allowDiscard()) return
  closeSummary()
  Object.assign(draft, row); savedSnapshot = snapshot(); publishedSnapshot.value = (row.share_path || row.share_link_type === 'pending') ? snapshot() : ''; savedAt.value = ''; error.value = ''; historyVisible.value = false
  tab.value = readOnly.value ? 'preview' : 'edit'
}
onMounted(() => props.context.history ? showHistory() : generate())
</script>
<style scoped>
.digest-toolbar { display:flex; align-items:center; justify-content:space-between; gap:12px; margin-bottom:16px; color:var(--tech-muted); }
.digest-preview { max-height:55vh; overflow:auto; padding:12px; background:var(--tech-panel-2); }
.digest-share { display:flex; align-items:center; flex-wrap:wrap; gap:10px; margin-top:16px; }
.share-note { color:var(--tech-muted); font-size:12px; }
.shortlink-warning { margin-top:12px; }
.saved-at { margin-right:12px; color:var(--tech-muted); font-size:12px; }
</style>
