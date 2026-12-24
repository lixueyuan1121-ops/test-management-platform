<template>
  <el-button link type="primary" class="feature-report-download" :title="filename" :loading="downloading" @click.stop="download">
    <slot>下载报告</slot>
  </el-button>
</template>

<script setup>
import { ref } from 'vue'
import { ElMessage } from 'element-plus'
import { downloadTaskFeatureReport } from '@/api'

const props = defineProps({ taskId: Number, filename: String })
const downloading = ref(false)

async function download() {
  downloading.value = true
  try {
    await downloadTaskFeatureReport(props.taskId, props.filename)
  } catch (error) {
    ElMessage.error(error.message || '功能报告下载失败')
  } finally {
    downloading.value = false
  }
}
</script>

<style scoped>
.feature-report-download { max-width: 100%; white-space: normal; overflow-wrap: anywhere; }
</style>
