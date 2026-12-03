<template>
  <span class="kind-badge" :class="kind">
    {{ kind === 'eval' ? '对话测评' : '功能测试' }}<b v-if="count != null">{{ count }}</b>
  </span>
</template>

<script setup>
defineProps({ kind: { type: String, required: true }, count: Number })
</script>

<style scoped>
.kind-badge { display:inline-flex; align-items:center; gap:4px; white-space:nowrap; font-size:12px; font-weight:600; line-height:18px; border-radius:4px; padding:0 6px; }
.task { color:var(--tech-action); background:var(--tech-signal-weak); }
.eval { color:var(--tech-cyan); background:var(--tech-cyan-bg); }
b { font-variant-numeric:tabular-nums; }
</style>
