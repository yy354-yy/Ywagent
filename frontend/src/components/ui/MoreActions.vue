<script setup lang="ts">
/* MoreActions：「⋯」溢出操作按钮——低频操作收敛进下拉菜单。
 * 用法：
 *   <MoreActions :actions="[
 *     { label: '删除', icon: 'node', danger: true, onClick: () => del(row) },
 *     { label: '恢复', onClick: () => restore(row), hidden: !canRestore },
 *   ]" />
 * 高频操作留在行/工具栏上，只把低频的传进来。
 *
 * 菜单通过 Teleport 挂到 body 并用 fixed 定位：
 * 表格/抽屉都是 overflow 滚动容器，absolute 菜单会被裁掉（表现为「选项被挡住，
 * 必须滚下去才看得到」）。浮层按按钮位置计算，视口下方放不下时自动向上展开。
 */
import { nextTick, onBeforeUnmount, onMounted, ref, type PropType } from 'vue'

export interface MoreAction {
  label: string
  icon?: string
  danger?: boolean
  disabled?: boolean
  hidden?: boolean
  divider?: boolean
  onClick: () => void | Promise<void>
}

const props = defineProps({
  actions: {
    type: Array as PropType<MoreAction[]>,
    required: true,
  },
  align: {
    type: String as PropType<'left' | 'right'>,
    default: 'right',
  },
})

const open = ref(false)
const root = ref<HTMLElement | null>(null)
const pop = ref<HTMLElement | null>(null)
const pos = ref({ top: 0, left: 0 })

function onDocClick(e: MouseEvent): void {
  const target = e.target as Node
  if (root.value?.contains(target) || pop.value?.contains(target)) return
  open.value = false
}

/* 浮层是 fixed：滚动/缩放后与行脱位，直接收起，避免菜单飘在错误的位置 */
function closeOnViewportChange(): void {
  if (open.value) open.value = false
}

onMounted(() => {
  document.addEventListener('click', onDocClick)
  window.addEventListener('scroll', closeOnViewportChange, true)
  window.addEventListener('resize', closeOnViewportChange)
})
onBeforeUnmount(() => {
  document.removeEventListener('click', onDocClick)
  window.removeEventListener('scroll', closeOnViewportChange, true)
  window.removeEventListener('resize', closeOnViewportChange)
})

function place(): void {
  const anchor = root.value
  const menu = pop.value
  if (!anchor || !menu) return
  const rect = anchor.getBoundingClientRect()
  const menuW = menu.offsetWidth
  const menuH = menu.offsetHeight
  const gap = 4
  const margin = 8

  let top = rect.bottom + gap
  if (top + menuH > window.innerHeight - margin) {
    // 下方放不下：向上展开；上方也放不下时贴住可视区底部
    top = rect.top - menuH - gap
    if (top < margin) top = Math.max(margin, window.innerHeight - menuH - margin)
  }
  let left = props.align === 'right' ? rect.right - menuW : rect.left
  left = Math.min(Math.max(margin, left), window.innerWidth - menuW - margin)
  pos.value = { top, left }
}

async function toggle(): Promise<void> {
  open.value = !open.value
  if (!open.value) return
  await nextTick()
  place()
}

async function run(a: MoreAction): Promise<void> {
  if (a.disabled) return
  open.value = false
  await a.onClick()
}
</script>

<template>
  <div ref="root" class="more-actions" @click.stop>
    <button
      type="button"
      class="more-btn"
      :class="{ 'is-open': open }"
      title="更多操作"
      aria-label="更多操作"
      @click.stop="toggle"
    >
      <span class="dots">⋯</span>
    </button>
    <Teleport to="body">
      <Transition name="more-pop">
        <div
          v-if="open"
          ref="pop"
          class="more-pop"
          :style="{ top: `${pos.top}px`, left: `${pos.left}px` }"
          role="menu"
          @click.stop
        >
          <template v-for="(a, i) in actions.filter((x) => !x.hidden)" :key="i">
            <div v-if="a.divider" class="more-divider" />
            <button
              v-else
              type="button"
              class="more-item"
              :class="{ 'is-danger': a.danger, 'is-disabled': a.disabled }"
              role="menuitem"
              @click="run(a)"
            >
              <span v-if="a.icon" class="more-ico">{{ a.icon }}</span>
              <span>{{ a.label }}</span>
            </button>
          </template>
          <div v-if="!actions.filter((x) => !x.hidden).length" class="more-empty">暂无操作</div>
        </div>
      </Transition>
    </Teleport>
  </div>
</template>

<style scoped>
.more-actions {
  position: relative;
  display: inline-flex;
}
.more-btn {
  width: 28px;
  height: 28px;
  display: grid;
  place-items: center;
  border: 1px solid var(--line);
  border-radius: 6px;
  background: transparent;
  color: var(--txt-3);
  cursor: pointer;
  transition: background 120ms var(--ease), color 120ms var(--ease), border-color 120ms var(--ease);
}
.more-btn:hover,
.more-btn.is-open {
  background: var(--raised);
  color: var(--txt);
  border-color: var(--line-hi);
}
.dots {
  font: 700 14px/1 var(--font-ui);
  letter-spacing: 1px;
  transform: translateY(-3px);
}
.more-pop {
  /* fixed + Teleport：不被表格/抽屉的 overflow 裁剪；层级高于弹窗(120) */
  position: fixed;
  z-index: 140;
  min-width: 132px;
  background: var(--float-bg);
  backdrop-filter: blur(16px);
  border: 1px solid var(--glass-line);
  border-radius: 8px;
  box-shadow: var(--e2);
  padding: 5px;
  animation: more-in 0.16s var(--ease) both;
}
@keyframes more-in {
  from { opacity: 0; transform: translateY(-4px); }
  to { opacity: 1; transform: none; }
}
.more-item {
  width: 100%;
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 7px 10px;
  border: 0;
  border-radius: 5px;
  background: transparent;
  color: var(--txt-2);
  font: 13px var(--font-ui);
  text-align: left;
  cursor: pointer;
  transition: background 100ms var(--ease), color 100ms var(--ease);
}
.more-item:hover {
  background: var(--raised);
  color: var(--txt);
}
.more-item.is-danger { color: var(--sev); }
.more-item.is-danger:hover { background: var(--sev-bg); }
.more-item.is-disabled { opacity: 0.45; cursor: not-allowed; }
.more-ico { width: 16px; text-align: center; opacity: 0.75; }
.more-divider { height: 1px; background: var(--line); margin: 4px 6px; }
.more-empty { padding: 10px; font-size: 12px; color: var(--txt-3); text-align: center; }
.more-pop-enter-active, .more-pop-leave-active { transition: opacity 0.14s var(--ease), transform 0.14s var(--ease); }
.more-pop-enter-from, .more-pop-leave-to { opacity: 0; transform: translateY(-4px); }
</style>
