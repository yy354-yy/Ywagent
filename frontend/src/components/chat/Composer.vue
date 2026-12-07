<script setup lang="ts">
/* 输入坞：Enter 发送 / Shift+Enter 换行；运行中发送键变为停止键 */
import { nextTick, ref } from 'vue'
import AppIcon from '@/components/icons/AppIcon.vue'

const emit = defineEmits<{ send: [text: string]; stop: [] }>()
const props = withDefaults(defineProps<{ disabled?: boolean; busy?: boolean }>(), {
  disabled: false,
  busy: false,
})
const draft = ref('')
const box = ref<HTMLTextAreaElement | null>(null)

function grow() {
  const el = box.value
  if (!el) return
  el.style.height = 'auto'
  el.style.height = `${Math.min(el.scrollHeight, 168)}px`
}

function onKeydown(e: KeyboardEvent) {
  if (props.disabled) return
  if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
    e.preventDefault()
    submit()
  }
}

function submit() {
  if (props.disabled) return
  const text = draft.value.trim()
  if (!text) return
  emit('send', text)
  draft.value = ''
  void nextTick(grow)
}
</script>

<template>
  <div class="composer">
    <div class="comp-dock" :class="{ 'is-busy': props.busy }">
      <button class="comp-plus" type="button" title="附件与工具（即将支持）" disabled>
        <AppIcon name="plus" :size="15" />
      </button>
      <textarea
        ref="box"
        v-model="draft"
        rows="1"
        :disabled="props.disabled"
        :placeholder="props.busy ? '本次运行进行中，可等待完成或点右侧停止' : '描述现象、贴一段日志，或直接问：这个库有哪些表？'"
        @keydown="onKeydown"
        @input="grow"
      />
      <button
        v-if="props.busy"
        class="comp-send is-stop"
        type="button"
        title="停止本次运行"
        @click="emit('stop')"
      >
        <AppIcon name="stop" :size="13" />
      </button>
      <button
        v-else
        class="comp-send"
        type="button"
        title="发送"
        :disabled="props.disabled"
        @click="submit"
      >
        <AppIcon name="send" :size="13" />
      </button>
    </div>
    <div class="comp-hint">
      <span v-if="props.busy" class="hint-busy"><i />分析运行中 · 可随时停止</span>
      <template v-else>
        <span><b>Enter</b>发送</span>
        <span><b>Shift Enter</b>换行</span>
        <span><b>Ctrl K</b>全局搜索</span>
      </template>
    </div>
  </div>
</template>

<style scoped>
.composer {
  flex: none;
  padding: 10px 26px 16px;
  background: linear-gradient(180deg, rgba(16, 19, 22, 0), rgba(16, 19, 22, 0.9) 44%);
}
.comp-dock {
  display: flex;
  align-items: flex-end;
  gap: 8px;
  max-width: 860px;
  margin: 0 auto;
  padding: 8px 8px 8px 10px;
  border-radius: 16px;
  border: 1px solid var(--glass-line-soft);
  background: rgba(10, 13, 15, 0.72);
  box-shadow: inset 0 1px 2px rgba(0, 0, 0, 0.42), 0 10px 30px rgba(0, 0, 0, 0.28);
  transition: border-color 0.24s ease, box-shadow 0.24s ease;
}
.comp-dock:focus-within {
  border-color: rgba(76, 141, 255, 0.44);
  box-shadow: inset 0 1px 2px rgba(0, 0, 0, 0.4), 0 0 0 3px rgba(76, 141, 255, 0.1), 0 14px 34px rgba(0, 0, 0, 0.32);
}
.comp-dock.is-busy {
  border-color: rgba(226, 163, 54, 0.3);
}
.comp-plus {
  flex: none;
  width: 30px;
  height: 30px;
  margin-bottom: 1px;
  display: grid;
  place-items: center;
  border: 1px solid var(--line);
  border-radius: 9px;
  background: transparent;
  color: var(--txt-3);
}
.comp-plus:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}
textarea {
  flex: 1;
  min-height: 30px;
  padding: 5px 0;
  background: none;
  border: none;
  outline: none;
  resize: none;
  color: var(--txt);
  font: 13.5px/1.6 var(--font-ui);
  scrollbar-width: thin;
}
textarea::placeholder {
  color: var(--txt-3);
}
textarea:disabled {
  cursor: not-allowed;
}
.comp-send {
  flex: none;
  width: 32px;
  height: 32px;
  border: none;
  border-radius: 10px;
  background: linear-gradient(150deg, #5c9bff, #2f6be0);
  color: #fff;
  display: grid;
  place-items: center;
  box-shadow: 0 1px 2px rgba(0, 0, 0, 0.4), 0 6px 16px rgba(48, 105, 230, 0.34), inset 0 1px 0 rgba(255, 255, 255, 0.26);
  cursor: pointer;
}
.comp-send:hover {
  filter: brightness(1.07);
}
.comp-send:active {
  transform: translateY(1px);
}
.comp-send:disabled {
  background: rgba(255, 255, 255, 0.08);
  color: var(--txt-3);
  box-shadow: none;
  cursor: not-allowed;
}
.comp-send.is-stop {
  background: rgba(255, 255, 255, 0.08);
  border: 1px solid rgba(255, 122, 113, 0.36);
  color: #ff9b93;
  box-shadow: none;
}
.comp-send.is-stop:hover {
  background: rgba(255, 90, 80, 0.16);
}
.comp-hint {
  display: flex;
  justify-content: center;
  gap: 16px;
  max-width: 860px;
  margin: 8px auto 0;
  font-size: 11px;
  color: var(--txt-3);
}
.comp-hint span b {
  font-family: var(--font-mono);
  font-size: 10px;
  font-weight: 400;
  color: var(--txt-2);
  border: 1px solid var(--line);
  border-radius: 4px;
  padding: 0 4px;
  margin-right: 4px;
}
.hint-busy {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  color: var(--warn);
}
.hint-busy i {
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: var(--warn);
  animation: hint-pulse 1.5s ease-in-out infinite;
}
@keyframes hint-pulse {
  50% {
    opacity: 0.3;
  }
}
@media (max-width: 900px) {
  .composer {
    padding: 8px 12px 12px;
  }
  .comp-hint {
    display: none;
  }
}
</style>
