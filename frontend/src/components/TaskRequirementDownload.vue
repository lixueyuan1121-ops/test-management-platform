<template>
  <el-button link type="primary" class="requirement-download" :title="filename" :loading="downloading" @click.stop="download">
    <slot>{{ filename }}</slot>
  </el-button>
</template>

<script setup>
import { ref } from 'vue'
import { ElMessage } from 'element-plus'
import { downloadTaskRequirement } from '@/api'

const props = defineProps({ taskId: Number, filename: String })
const downloading = ref(false)

async function download() {
  downloading.value = true
  try {
    await downloadTaskRequirement(props.taskId, props.filename)
  } catch (error) {
    ElMessage.error(error.message || '需求文档下载失败')
  } finally {
    downloading.value = false
  }
}
</script>

<style scoped>
.requirement-download { max-width: 100%; white-space: normal; overflow-wrap: anywhere; }
</style>
