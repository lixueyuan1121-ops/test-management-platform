<template>
  <el-dialog :model-value="true" title="填写 APP 发版记录" width="min(840px, 96vw)"
    :close-on-click-modal="false" :show-close="!saving" :before-close="close">
    <el-form label-position="top" :disabled="saving" class="app-release">
      <el-form-item label="归属版本"><el-select v-model="version" @change="load">
        <el-option v-for="v in versions" :key="v" :label="v" :value="v" />
      </el-select></el-form-item>
      <el-form-item label="本次任务">
        <el-checkbox-group v-model="taskIds">
          <el-checkbox v-for="task in versionTasks" :key="task.id" :value="task.id">
            #{{ task.id }} {{ task.title.split('\n')[0] }}
          </el-checkbox>
        </el-checkbox-group>
      </el-form-item>
      <el-form-item label="发版产品" required>
        <el-select v-model="products" multiple :loading="loading" placeholder="选择本次发版的产品" @change="resetChoices">
          <el-option v-for="(platform, product) in preview.products" :key="product" :label="product" :value="product" />
        </el-select>
      </el-form-item>
      <el-alert v-if="loadError" type="error" title="发版信息加载失败" :closable="false">
        <el-button link @click="load">重新加载</el-button>
      </el-alert>
      <el-button v-if="stale" link @click="load">重新读取任务和发版记录</el-button>
      <template v-if="products.length">
        <section v-for="section in manualSections" :key="section.key" class="assignment">
          <strong>#{{ section.task_id }} · {{ section.platform || '未标端别' }} · 请确认归属</strong>
          <p>{{ section.text }}</p>
          <el-checkbox-group v-model="choices[section.key]">
            <el-checkbox v-for="product in section.available" :key="product" :value="product">{{ product }}</el-checkbox>
          </el-checkbox-group>
        </section>
        <details v-if="skipped.length" class="skipped">
          <summary>{{ skipped.length }} 段内容本次未填入</summary>
          <p v-for="s in skipped" :key="s.key">#{{ s.task_id }} · {{ s.platform || '未标端别' }} · {{ s.text }}
            <small v-if="s.archived.length">已归档：{{ s.archived.join('、') }}</small></p>
        </details>
        <el-form-item v-if="products.some(p => !drafts[p]?.release_id)" label="发版日期" required>
          <el-date-picker v-model="releaseDate" type="date" value-format="YYYY-MM-DD" />
        </el-form-item>
        <section v-for="product in products" :key="product" class="product">
          <h3>{{ product }}</h3>
          <template v-if="drafts[product]">
            <el-form-item label="目标记录">
              <el-select v-model="drafts[product].release_id">
                <el-option :value="0" label="新建发版记录" />
                <el-option v-for="r in preview.records.filter(r => r.product === product)" :key="r.id"
                  :value="r.id" :label="'追加到 ' + r.date + ' 的记录 #' + r.id" />
              </el-select>
            </el-form-item>
            <details v-if="drafts[product].release_id"><summary>已有上线内容</summary>
              <p>{{ preview.records.find(r => r.id === drafts[product].release_id)?.content || '（无）' }}</p>
            </details>
            <el-form-item label="本次上线内容" required>
              <el-input v-model="drafts[product].content" type="textarea" :rows="4" maxlength="50000"
                placeholder="确认任务与产品归属后，可在这里编辑上线内容" />
            </el-form-item>
            <template v-if="!drafts[product].release_id">
              <el-form-item label="发版渠道"><el-select v-model="drafts[product].channel" multiple filterable allow-create default-first-option>
                <el-option v-for="c in channels" :key="c" :value="c" :label="c" />
              </el-select></el-form-item>
              <el-form-item label="备忘"><el-input v-model="drafts[product].memo" type="textarea" :rows="1" /></el-form-item>
            </template>
          </template>
        </section>
      </template>
    </el-form>
    <template #footer>
      <el-button :disabled="saving" @click="close">取消</el-button>
      <el-button type="primary" :loading="saving" :disabled="!canSave" @click="save">保存 {{ products.length }} 条产品记录</el-button>
    </template>
  </el-dialog>
</template>
<script setup>
import { computed, onMounted, ref, watchEffect } from 'vue'
import { ElMessage } from 'element-plus'
import { previewAppReleases, saveAppReleases } from '@/api/taskLedger'
import { localDate } from '@/utils/taskLedger'
import { mapReleaseSections, productReleaseContent } from '@/utils/appTaskRelease'

const props = defineProps({ rows: Array, projectId: Number })
const emit = defineEmits(['close', 'saved'])
const versions = [...new Set(props.rows.map(t => t.target_version))].sort()
const version = ref(versions[0])
const versionTasks = computed(() => props.rows.filter(t => t.target_version === version.value))
const channels = ['官网', '自升级', '全渠道', 'App Store', '内测']
const blankPreview = () => ({ products: {}, sections: [], records: [] })
const preview = ref(blankPreview()), products = ref([]), taskIds = ref([])
const choices = ref(Object.create(null)), drafts = ref(Object.create(null))
const releaseDate = ref(localDate()), loading = ref(false), loadError = ref(false), saving = ref(false)
const stale = ref(false)
let sequence = 0

function resetChoices() {
  choices.value = Object.fromEntries(preview.value.sections.map(s => [s.key, []]))
}
async function load() {
  const current = ++sequence
  loading.value = true
  loadError.value = false
  stale.value = false
  preview.value = blankPreview()
  products.value = []
  drafts.value = Object.create(null)
  taskIds.value = versionTasks.value.map(t => t.id)
  try {
    const data = await previewAppReleases({ project_id: props.projectId, task_ids: taskIds.value, version: version.value })
    if (current === sequence) {
      preview.value = data
      resetChoices()
    }
  } catch {
    if (current === sequence) loadError.value = true
  } finally {
    if (current === sequence) loading.value = false
  }
}
const sections = computed(() => {
  const ids = new Set(taskIds.value)
  return mapReleaseSections(preview.value.sections.filter(s => ids.has(s.task_id)), products.value, preview.value.products, choices.value)
})
const manualSections = computed(() => sections.value.filter(s => s.manual))
const skipped = computed(() => sections.value.filter(s => !s.available.length))
watchEffect(() => {
  for (const product of products.value) {
    const source = productReleaseContent(sections.value, product)
    if (!drafts.value[product]) drafts.value[product] = { release_id: 0, channel: [], memo: '', source: null, content: '' }
    const draft = drafts.value[product]
    if (draft.source !== source) {
      draft.source = source
      draft.content = source
    }
  }
})
const canSave = computed(() => !loading.value && !loadError.value && !!products.value.length &&
  manualSections.value.every(s => s.assigned.length) && products.value.every(p => {
    const draft = drafts.value[p]
    return draft?.source && draft.content.trim() && (draft.release_id || releaseDate.value)
  }))
function close() { if (!saving.value) emit('close') }
async function save() {
  if (saving.value || !canSave.value) return
  saving.value = true
  try {
    const result = await saveAppReleases({
      project_id: props.projectId, version: version.value, task_ids: taskIds.value,
      release_date: releaseDate.value || localDate(),
      assignments: Object.fromEntries(sections.value.filter(s => s.assigned.length).map(s => [s.key, s.assigned])),
      products: products.value.map(product => {
        const { release_id, content, channel, memo } = drafts.value[product]
        return { product, release_id: release_id || null, content, channel, memo }
      })
    })
    ElMessage.success('已保存 ' + result.length + ' 条产品发版记录')
    emit('saved', result)
  } catch {
    stale.value = true
  } finally { saving.value = false }
}
onMounted(load)
</script>
<style scoped>
.app-release section { margin: 12px 0 20px; padding: 14px 16px; border: 1px solid var(--el-border-color); border-radius: 8px }
.app-release .assignment { border-left: 3px solid var(--el-color-warning) }
.app-release h3 { margin: 0 0 14px }
.app-release p { margin: 8px 0; white-space: pre-wrap; overflow-wrap: anywhere }
.app-release small { display: block; color: var(--el-text-color-secondary) }
.app-release summary { cursor: pointer }
.app-release .skipped { margin: 12px 0 }
.app-release .el-checkbox { height: auto; min-height: 32px; white-space: normal }
</style>
