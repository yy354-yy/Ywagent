<script setup lang="ts">
/* 用户消息气泡（右侧）：标签 + 玻璃气泡 */
const props = defineProps<{ who: string; text: string }>()
</script>

<template>
  <div class="msg-user fade-in">
    <div class="mu-meta"><span class="who">{{ props.who }}</span></div>
    <div class="mu-bubble">{{ props.text }}</div>
  </div>
</template>

<style scoped>
.msg-user {
  align-self: flex-end;
  display: flex;
  flex-direction: column;
  align-items: flex-end;
  gap: 5px;
  max-width: min(76%, 620px);
}
.mu-meta {
  padding-right: 4px;
  font-size: 10.5px;
  letter-spacing: 0.04em;
  color: var(--txt-3);
}
.mu-bubble {
  padding: 10px 14px;
  border-radius: 15px 15px 5px 15px;
  border: 1px solid rgba(145, 168, 204, 0.3);
  background: linear-gradient(150deg, rgba(145, 168, 204, 0.2), rgba(145, 168, 204, 0.09));
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.08);
  color: #e9f1ff;
  font-size: 13.5px;
  line-height: 1.66;
  white-space: pre-wrap;
  word-break: break-word;
}
</style>
