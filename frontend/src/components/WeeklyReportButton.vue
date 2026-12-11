<template>
  <el-button type="primary" title="汇总有发布权限的所有项目" @click="open">生成本周周报</el-button>
  <el-dialog v-model="visible" title="本周团队周报" width="min(660px, 95vw)" append-to-body>
    <p v-if="loading" role="status">正在汇总各项目的工作记录，并生成 HTML 分享链接…</p>
    <el-alert v-if="error" :title="error" type="error" :closable="false" />
    <template v-if="report">
      <h3>{{ report.title }}</h3>
      <p class="summary">{{ report.summary }}</p>
      <el-link v-if="report.share_url" :href="report.share_url" type="primary" target="_blank" rel="noopener noreferrer">
        {{ report.share_url }}
      </el-link>
      <p v-if="report.link_type === 'direct'" class="note">Work 分享暂不可用，可以转发上方已验证的 HTML 直链。</p>
      <p v-if="!report.share_url" class="note">公开链接暂不可用。可先预览完整周报，稍后重试分享。</p>
      <details>
        <summary>预览完整 HTML 周报</summary>
        <iframe v-if="visible" sandbox="" title="完整团队周报" :srcdoc="report.html" />
      </details>
      <el-input v-if="manualCopy" aria-label="手动复制周报" type="textarea" readonly :model-value="shareText"
                :rows="6" @focus="$event.target.select()" />
    </template>
    <template #footer>
      <el-button @click="visible = false">关闭</el-button>
      <el-button v-if="error || (report && report.link_type !== 'work_share')" :loading="loading" @click="generate">
        {{ report ? '重新生成并分享' : '重试' }}
      </el-button>
      <el-button v-if="report?.share_url" type="primary" :disabled="loading" @click="copy">复制小结和链接</el-button>
    </template>
  </el-dialog>
</template>

<script setup>
import { computed, onBeforeUnmount, ref } from 'vue'
import { ElMessage } from 'element-plus'
import http from '@/api/http'

const visible = ref(false), loading = ref(false), error = ref(''), report = ref(null), manualCopy = ref(false)
const shareText = computed(() => report.value
  ? [report.value.title, report.value.summary, '完整周报 ' + report.value.share_url].join('\n\n') : '')
let controller
onBeforeUnmount(() => controller?.abort())

function open() {
  visible.value = true
  generate()
}
async function generate() {
  if (loading.value) return
  loading.value = true
  error.value = ''
  manualCopy.value = false
  report.value = null
  controller = new AbortController()
  try {
    report.value = await http.post('/stats/weekly-report', null, { silent: true, timeout: 510000, signal: controller.signal })
  } catch (err) {
    if (!controller.signal.aborted) error.value = err.response?.data?.msg || '周报生成失败，请重试。'
  } finally {
    loading.value = false
  }
}
async function copy() {
  try {
    await navigator.clipboard.writeText(shareText.value)
    ElMessage.success('周报小结和链接已复制')
  } catch {
    manualCopy.value = true
    ElMessage.info('请选择下方文字复制')
  }
}
</script>

<style scoped>
h3 { margin: 0 0 12px; font-size: 17px }
.summary { white-space: pre-line; line-height: 1.9; margin: 0 0 16px }
.el-link { max-width: 100%; overflow-wrap: anywhere }
.note { color: var(--el-text-color-secondary) }
details { margin-top: 18px }
summary { cursor: pointer; color: var(--el-color-primary) }
iframe { width: 100%; height: 52vh; margin-top: 10px; border: 1px solid var(--el-border-color); border-radius: 6px }
</style>
