<script setup lang="ts">
/* 行式候选列表：radio + 序号 + 倒计时；确认后立即锁定 */
import { computed, onMounted, onUnmounted, ref } from 'vue'
import AppIcon from '@/components/icons/AppIcon.vue'
import type { CandidateSet } from '@/api/types'

const props = defineProps<{ set: CandidateSet; chosenIndex: number | null; remainMs: number }>()
const emit = defineEmits<{ select: [setId: string, index: number] }>()
const remain = ref(props.remainMs)
let timer: number | undefined

onMounted(() => {
  timer = window.setInterval(() => {
    remain.value = Math.max(0, remain.value - 1000)
  }, 1000)
})
onUnmounted(() => window.clearInterval(timer))

const remainText = computed(() => {
  const s = Math.floor(remain.value / 1000)
  return `${Math.floor(s / 60)}m${String(s % 60).padStart(2, '0')}s`
})
function pick(index: number) {
  emit('select', props.set.candidate_set_id, index)
}
</script>

<template>
  <section class="cand fade-in" aria-label="候选事件确认">
    <header class="cand-head">
      <span class="cand-kicker">CONFIRM</span>
      <h3>候选事件（请确认归属）</h3>
      <span class="cd" :class="{ expired: remain === 0 }">
        {{ remain > 0 ? remainText : '已超时' }}
      </span>
    </header>
    <div class="cand-list">
      <button
        v-for="opt in props.set.options"
        :key="opt.index"
        type="button"
        class="row focusable"
        :class="{ pick: props.chosenIndex === opt.index }"
        :disabled="remain === 0 || props.chosenIndex !== null"
        @click="pick(opt.index)"
      >
        <span class="radio"><span class="radio-dot" /></span>
        <span class="idx mono">{{ String(opt.index).padStart(2, '0') }}</span>
        <span class="body-cell">
          <span class="t">{{ opt.label }}</span>
          <span class="sub">{{ opt.summary }}</span>
        </span>
        <span v-if="props.chosenIndex === opt.index" class="tick"><AppIcon name="check" :size="13" /></span>
        <span v-else class="go">选择</span>
      </button>
    </div>
    <p class="cand-foot">
      <template v-if="remain > 0">超时后按默认归并策略并入事件 1</template>
      <template v-else>已超时，系统将按默认归并策略处理</template>
    </p>
  </section>
</template>

<style scoped>
.cand {
  max-width: 100%;
  padding-left: 16px;
  border-left: 2px solid var(--warn);
}
.cand-head {
  display: flex;
  align-items: baseline;
  gap: 9px;
  margin-bottom: 9px;
}
.cand-kicker {
  font-family: var(--font-mono);
  font-size: 9.5px;
  letter-spacing: 0.16em;
  color: var(--warn);
}
.cand-head h3 {
  font-size: 13.5px;
  font-weight: 660;
  color: var(--txt);
}
.cd {
  margin-left: auto;
  padding: 1px 8px;
  border-radius: 999px;
  border: 1px solid rgba(226, 163, 54, 0.3);
  background: rgba(226, 163, 54, 0.08);
  font-family: var(--font-mono);
  font-size: 10.5px;
  color: #efb95f;
}
.cd.expired {
  border-color: var(--line);
  background: transparent;
  color: var(--txt-3);
}
.cand-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.row {
  display: flex;
  align-items: center;
  gap: 11px;
  width: 100%;
  padding: 9px 12px;
  border: 1px solid var(--glass-line-soft);
  border-radius: 11px;
  background: rgba(255, 255, 255, 0.022);
  text-align: left;
  transition: border-color 0.2s ease, background 0.2s ease;
}
.row:hover:not(:disabled) {
  border-color: rgba(226, 163, 54, 0.36);
  background: rgba(226, 163, 54, 0.06);
}
.row.pick {
  border-color: rgba(145, 168, 204, 0.4);
  background: rgba(145, 168, 204, 0.1);
}
.row:disabled {
  cursor: default;
  opacity: 0.72;
}
.row.pick:disabled {
  opacity: 1;
}
.radio {
  flex: none;
  width: 15px;
  height: 15px;
  border-radius: 50%;
  border: 1.5px solid var(--line-strong);
  display: grid;
  place-items: center;
}
.row.pick .radio {
  border-color: var(--acc);
}
.radio-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: transparent;
}
.row.pick .radio-dot {
  background: var(--acc);
}
.idx {
  flex: none;
  font-size: 10px;
  color: var(--txt-3);
}
.body-cell {
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.t {
  font-size: 12.5px;
  color: var(--txt);
}
.sub {
  font-size: 11px;
  color: var(--txt-3);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.go {
  flex: none;
  margin-left: auto;
  font-size: 10.5px;
  color: var(--txt-3);
}
.row:hover:not(:disabled) .go {
  color: #efb95f;
}
.tick {
  flex: none;
  margin-left: auto;
  display: grid;
  place-items: center;
  width: 22px;
  height: 22px;
  border-radius: 7px;
  background: rgba(145, 168, 204, 0.16);
  color: #cdd8e8;
}
.cand-foot {
  margin-top: 8px;
  font-size: 10.5px;
  color: var(--txt-3);
}
</style>
