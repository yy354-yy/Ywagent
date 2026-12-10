<script setup lang="ts">
/* GuideStrip：页面「怎么用」引导条。
 * 目的：把复杂业务页的操作顺序讲清楚（先看什么、再点什么），而不是堆技术字段。
 * 可折叠，折叠状态可选按 storageKey 记忆。 */
import { ref } from 'vue'
import AppIcon from '@/components/icons/AppIcon.vue'

const props = withDefaults(
  defineProps<{
    title: string
    steps: Array<{ title: string; text: string }>
    storageKey?: string
  }>(),
  { storageKey: '' },
)

const storage = props.storageKey ? `yw_guide_${props.storageKey}` : ''
function initialOpen(): boolean {
  if (!storage) return true
  try {
    return localStorage.getItem(storage) !== 'closed'
  } catch {
    return true
  }
}

const open = ref(initialOpen())

function toggle(): void {
  open.value = !open.value
  if (!storage) return
  try {
    localStorage.setItem(storage, open.value ? 'open' : 'closed')
  } catch {
    /* localStorage 不可用时只影响记忆，不影响使用 */
  }
}
</script>

<template>
  <section class="guide" :class="{ 'is-closed': !open }">
    <button class="guide-head" type="button" :aria-expanded="open" @click="toggle">
      <span class="guide-title">
        <AppIcon name="sparkle" :size="13" />
        {{ title }}
      </span>
      <span class="guide-toggle">
        {{ open ? '收起' : '展开' }}
        <AppIcon name="chevronDown" :size="12" class="guide-caret" :class="{ 'is-open': open }" />
      </span>
    </button>
    <ol v-if="open" class="guide-steps">
      <li v-for="(step, i) in steps" :key="i">
        <span class="guide-no">{{ i + 1 }}</span>
        <div class="guide-body">
          <strong>{{ step.title }}</strong>
          <span>{{ step.text }}</span>
        </div>
      </li>
    </ol>
  </section>
</template>

<style scoped>
.guide {
  margin: 0 0 14px;
  padding: 10px 14px 12px;
  border: 1px solid var(--glass-line-soft);
  border-radius: 12px;
  background:
    linear-gradient(180deg, rgba(255, 255, 255, 0.035), rgba(255, 255, 255, 0)),
    rgba(0, 0, 0, 0.16);
}
.guide.is-closed {
  padding-bottom: 10px;
}
.guide-head {
  display: flex;
  width: 100%;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 0;
  border: 0;
  background: transparent;
  color: var(--txt-2);
  font-size: 12px;
  cursor: pointer;
}
.guide-title {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  font-weight: 600;
  color: var(--txt);
}
.guide-toggle {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 11px;
  color: var(--txt-3);
}
.guide-caret {
  transition: transform 180ms var(--ease);
}
.guide-caret.is-open {
  transform: rotate(180deg);
}
.guide-steps {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
  gap: 8px 22px;
  margin: 10px 0 0;
  padding: 0;
  list-style: none;
}
.guide-steps li {
  display: flex;
  align-items: flex-start;
  gap: 9px;
  min-width: 0;
}
.guide-no {
  flex: none;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 18px;
  height: 18px;
  margin-top: 1px;
  border-radius: 50%;
  border: 1px solid var(--line-strong);
  color: var(--txt-3);
  font-size: 10px;
  font-family: var(--font-mono);
}
.guide-body {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
  line-height: 1.55;
}
.guide-body strong {
  color: var(--txt-2);
  font-size: 11.5px;
  font-weight: 550;
}
.guide-body span {
  color: var(--txt-3);
  font-size: 11px;
}
</style>
