<script setup lang="ts">
/* 表单弹窗：居中浮层（原右抽屉统一改为居中）。
 * 关闭规则（2026-12-09）：默认只有右上角「关闭」按钮能关闭，
 * 点遮罩 / Esc 都不关闭，避免误触后丢失已填表单；需要时显式传
 * close-on-backdrop / close-on-esc。 */
const open = defineModel<boolean>('open', { default: false })

const props = withDefaults(
  defineProps<{
    title?: string
    width?: number
    closeOnBackdrop?: boolean
    closeOnEsc?: boolean
  }>(),
  { title: '', width: 480, closeOnBackdrop: false, closeOnEsc: false },
)

function close(): void {
  open.value = false
}

function onBackdrop(): void {
  if (props.closeOnBackdrop) close()
}

function onKeydown(e: KeyboardEvent): void {
  if (e.key === 'Escape' && props.closeOnEsc) close()
}
</script>

<template>
  <Teleport to="body">
    <Transition name="ui-drawer">
      <div v-if="open" class="ui-drawer-mask" @keydown="onKeydown" @click.self="onBackdrop">
        <aside
          class="ui-drawer"
          :style="{ width: `${width}px` }"
          role="dialog"
          aria-modal="true"
          :aria-label="title"
          tabindex="-1"
        >
          <header class="ui-drawer__head">
            <span class="ui-drawer__title">{{ title }}</span>
            <button class="ui-drawer__close" type="button" aria-label="关闭" @click="close">
              <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5">
                <path d="M4 4l8 8M12 4l-8 8" />
              </svg>
            </button>
          </header>
          <div class="ui-drawer__body">
            <slot />
          </div>
          <footer v-if="$slots.footer" class="ui-drawer__footer">
            <slot name="footer" />
          </footer>
        </aside>
      </div>
    </Transition>
  </Teleport>
</template>

<style scoped>
.ui-drawer-mask {
  position: fixed;
  inset: 0;
  z-index: 120;
  display: grid;
  place-items: center;
  padding: 32px;
  background: rgba(4, 7, 13, 0.62);
  backdrop-filter: blur(8px);
  -webkit-backdrop-filter: blur(8px);
}
.ui-drawer {
  position: relative;
  max-width: calc(100vw - 64px);
  max-height: calc(100vh - 64px);
  display: flex;
  flex-direction: column;
  overflow: hidden;
  border: 1px solid var(--glass-line);
  border-radius: 20px;
  background:
    linear-gradient(180deg, rgba(255, 255, 255, 0.045), rgba(255, 255, 255, 0) 26%),
    linear-gradient(150deg, rgba(30, 35, 39, 0.99), rgba(15, 19, 22, 0.99));
  box-shadow:
    var(--e3),
    inset 0 1px 0 rgba(255, 255, 255, 0.09),
    inset 0 0 0 1px rgba(255, 255, 255, 0.02);
  background-clip: padding-box;
  isolation: isolate;
}
.ui-drawer__head {
  min-height: 62px;
  flex: none;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 18px;
  padding: 15px 20px 13px;
  border-bottom: 1px solid var(--line);
}
.ui-drawer__title {
  font-size: 15px;
  font-weight: 680;
  letter-spacing: -0.015em;
  color: var(--txt);
}
.ui-drawer__close {
  width: 30px;
  height: 30px;
  display: grid;
  place-items: center;
  flex: none;
  background: transparent;
  border: 1px solid transparent;
  border-radius: 9px;
  color: var(--txt-3);
  cursor: pointer;
  transition: background 150ms ease, border-color 150ms ease, color 150ms ease;
}
.ui-drawer__close:hover {
  border-color: var(--line);
  background: rgba(255, 255, 255, 0.06);
  color: var(--txt);
}
.ui-drawer__close:focus-visible {
  outline: 2px solid var(--acc);
  outline-offset: 1px;
}
.ui-drawer__body {
  flex: 1 1 auto;
  min-height: 0;
  overflow: auto;
  padding: 20px;
}
.ui-drawer__footer {
  flex: none;
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 9px;
  padding: 13px 20px 15px;
  border-top: 1px solid var(--line);
}
.ui-drawer-enter-active,
.ui-drawer-leave-active {
  transition: opacity 170ms ease;
}
.ui-drawer-enter-active .ui-drawer,
.ui-drawer-leave-active .ui-drawer {
  transition: transform 170ms var(--ease-premium), opacity 170ms ease;
}
.ui-drawer-enter-from,
.ui-drawer-leave-to {
  opacity: 0;
}
.ui-drawer-enter-from .ui-drawer,
.ui-drawer-leave-to .ui-drawer {
  opacity: 0;
  transform: translateY(14px) scale(0.982);
}
@media (max-width: 720px) {
  .ui-drawer-mask {
    padding: 0;
    place-items: end stretch;
  }
  .ui-drawer {
    width: 100% !important;
    max-width: none;
    max-height: 94vh;
    border-radius: 20px 20px 0 0;
  }
}
</style>
