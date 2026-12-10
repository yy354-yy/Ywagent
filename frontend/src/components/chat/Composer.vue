<script setup lang="ts">
/* 悬浮玻璃输入岛：Enter 发送 / Shift+Enter 换行；运行中发送键变为停止键
 * 新会话时与欢迎区同处居中竖列，发出首条消息后 450ms 落回底部。 */
import { nextTick, ref, watch } from 'vue'
import AppIcon from '@/components/icons/AppIcon.vue'
import AgentOrb from './AgentOrb.vue'
import { setComposerLift } from '@/composables/motion'

const emit = defineEmits<{ send: [text: string]; stop: [] }>()
const props = withDefaults(defineProps<{ disabled?: boolean; busy?: boolean; centered?: boolean }>(), {
  disabled: false,
  busy: false,
  centered: false,
})
const draft = ref('')
const box = ref<HTMLTextAreaElement | null>(null)
const root = ref<HTMLElement | null>(null)

function grow() {
  const el = box.value
  if (!el) return
  el.style.height = 'auto'
  el.style.height = `${Math.min(el.scrollHeight, 180)}px`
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

/* 空态时输入岛与欢迎区同处一条居中竖列（见 .composer.is-centered 的流式布局），
 * 这里只负责“新会话 ↔ 首条消息”切换时的位移过渡：
 * 切换前量旧位置，落位后从差值滑回 0，避免输入岛瞬移。 */
let lastTop: number | null = null

function capturePosition() {
  lastTop = root.value?.getBoundingClientRect().top ?? null
}

async function settlePosition() {
  const el = root.value
  const previous = lastTop
  lastTop = null
  if (!el || previous === null) return
  await nextTick()
  const dy = previous - el.getBoundingClientRect().top
  if (Math.abs(dy) < 2) return
  setComposerLift(el, dy, false)
  requestAnimationFrame(() => setComposerLift(el, 0, true))
}

watch(() => props.centered, capturePosition, { flush: 'pre' })
watch(() => props.centered, () => void settlePosition(), { flush: 'post' })
</script>

<template>
  <div ref="root" class="composer" :class="{ 'is-centered': props.centered }">
    <div class="comp-island" :class="{ 'is-busy': props.busy }">
      <span class="island-sheen" aria-hidden="true" />
      <div class="comp-main">
        <button class="comp-plus" type="button" title="附件与工具暂未开放" disabled>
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
      <div class="comp-foot">
        <span class="comp-agent">
          <AgentOrb :size="16" :state="props.busy ? 'thinking' : 'idle'" />
          <span>智能运维助手</span>
          <span class="agent-route">自动路由</span>
        </span>
        <span class="comp-keys">
          <template v-if="props.busy"><i class="busy-dot" />分析运行中 · 可随时停止</template>
          <template v-else><b>Enter</b>发送<span class="sep">·</span><b>Shift Enter</b>换行</template>
        </span>
      </div>
    </div>
  </div>
</template>

<style scoped>
.composer {
  position: absolute;
  left: 0;
  right: 0;
  bottom: 0;
  z-index: 6;
  padding: 12px 26px 16px;
  pointer-events: none;
  background: linear-gradient(180deg, rgba(8, 11, 17, 0), rgba(8, 11, 17, 0.72) 46%, rgba(8, 11, 17, 0.92));
}
/* 空态：输入岛不再绝对定位上浮，而是与欢迎区排在同一条竖列里，
 * 由 .stream 的 margin-top:auto 与这里的 margin-bottom:auto 平分剩余空间，
 * 因而无论窗口多高都不会压住快捷问题。 */
.composer.is-centered {
  position: static;
  margin-bottom: auto;
  padding: 18px 26px 0;
  background: none;
}
.comp-island {
  position: relative;
  width: 100%;
  max-width: 880px;
  margin: 0 auto;
  padding: 10px 12px 8px 14px;
  border-radius: 20px;
  border: 1px solid rgba(187, 188, 203, 0.24);
  background:
    radial-gradient(120% 90% at 12% -4%, rgba(255, 255, 255, 0.12), transparent 52%),
    radial-gradient(60% 50% at 92% 108%, rgba(137, 128, 170, 0.14), transparent 64%),
    linear-gradient(155deg, rgba(34, 42, 57, 0.92), rgba(13, 18, 27, 0.95));
  box-shadow:
    inset 0 1px 0 rgba(255, 255, 255, 0.16),
    inset 0 -1px 0 rgba(0, 0, 0, 0.55),
    0 22px 54px rgba(0, 0, 0, 0.58),
    0 2px 6px rgba(0, 0, 0, 0.44);
  backdrop-filter: blur(30px) saturate(1.2);
  -webkit-backdrop-filter: blur(30px) saturate(1.2);
  pointer-events: auto;
  transition: border-color 0.24s ease, box-shadow 0.24s ease;
}
.island-sheen {
  position: absolute;
  inset: 0;
  border-radius: inherit;
  pointer-events: none;
  background:
    radial-gradient(60% 46% at 18% 0%, rgba(255, 255, 255, 0.09), transparent 68%),
    radial-gradient(40% 30% at 92% 100%, rgba(137, 128, 170, 0.12), transparent 74%);
  mix-blend-mode: screen;
}
.comp-island:focus-within {
  border-color: rgba(145, 168, 204, 0.42);
  box-shadow:
    inset 0 1px 0 rgba(255, 255, 255, 0.12),
    0 0 0 3px rgba(145, 168, 204, 0.1),
    0 22px 52px rgba(0, 0, 0, 0.56);
}
.comp-island.is-busy {
  border-color: rgba(213, 168, 102, 0.34);
}
.comp-main {
  display: flex;
  align-items: flex-end;
  gap: 8px;
  min-height: 34px;
}
.comp-plus {
  flex: none;
  width: 30px;
  height: 30px;
  margin-bottom: 2px;
  display: grid;
  place-items: center;
  border: 1px solid rgba(187, 188, 203, 0.14);
  border-radius: 9px;
  background: rgba(255, 255, 255, 0.035);
  color: var(--txt-3);
}
.comp-plus:disabled {
  opacity: 0.4;
  cursor: not-allowed;
}
textarea {
  flex: 1;
  min-height: 30px;
  padding: 5px 2px;
  background: none;
  border: none;
  outline: none;
  resize: none;
  color: var(--txt);
  font: 13.5px/1.65 var(--font-ui);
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
  width: 36px;
  height: 36px;
  border: 1px solid rgba(255, 255, 255, 0.55);
  border-radius: 50%;
  background:
    radial-gradient(circle at 32% 22%, rgba(255, 255, 255, 0.85), transparent 48%),
    linear-gradient(150deg, #e4e8ef 0%, #b3bfd1 52%, #c2bad6 100%);
  color: #070a10;
  display: grid;
  place-items: center;
  box-shadow:
    0 1px 2px rgba(0, 0, 0, 0.45),
    0 8px 22px rgba(145, 168, 204, 0.34),
    0 0 0 3px rgba(145, 168, 204, 0.09),
    inset 0 1px 0 rgba(255, 255, 255, 0.85);
  cursor: pointer;
  transition: transform 0.18s var(--ease-premium), filter 0.18s ease, box-shadow 0.18s ease;
}
.comp-send:hover {
  filter: brightness(1.06);
  box-shadow:
    0 1px 2px rgba(0, 0, 0, 0.45),
    0 10px 26px rgba(145, 168, 204, 0.42),
    0 0 0 4px rgba(145, 168, 204, 0.14),
    inset 0 1px 0 rgba(255, 255, 255, 0.9);
}
.comp-send:active {
  transform: translateY(1px) scale(0.97);
}
.comp-send:disabled {
  background: rgba(255, 255, 255, 0.07);
  border-color: rgba(187, 188, 203, 0.12);
  color: var(--txt-3);
  box-shadow: none;
  cursor: not-allowed;
}
.comp-send.is-stop {
  background: rgba(255, 255, 255, 0.06);
  border: 1px solid rgba(229, 134, 127, 0.4);
  color: #f1a9a3;
  box-shadow: none;
}
.comp-send.is-stop:hover {
  background: rgba(229, 134, 127, 0.14);
}
.comp-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-top: 7px;
  padding: 6px 2px 0;
  border-top: 1px solid rgba(187, 188, 203, 0.08);
  font-size: 10.5px;
  color: var(--txt-3);
}
.comp-agent {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  color: var(--txt-2);
}
.agent-route {
  padding: 0 6px;
  border: 1px solid rgba(187, 188, 203, 0.12);
  border-radius: 999px;
  font-family: var(--font-mono);
  font-size: 9px;
  color: var(--txt-3);
}
.comp-keys {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  white-space: nowrap;
}
.comp-keys b {
  font-family: var(--font-mono);
  font-size: 9.5px;
  font-weight: 400;
  color: var(--txt-2);
  border: 1px solid rgba(187, 188, 203, 0.12);
  border-radius: 4px;
  padding: 0 4px;
}
.comp-keys .sep {
  opacity: 0.5;
}
.busy-dot {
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
  .composer.is-centered {
    padding: 14px 12px 0;
  }
  .comp-keys {
    display: none;
  }
}
@media (prefers-reduced-motion: reduce) {
  .comp-send,
  .comp-island {
    transition: none;
  }
}
</style>
