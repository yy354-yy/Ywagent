<script setup lang="ts">
import { onBeforeUnmount, watch } from 'vue'

const open = defineModel<boolean>('open', { default: false })

const props = withDefaults(
  defineProps<{
    title?: string
    description?: string
    width?: number
    /** 默认 false：点遮罩不关闭，避免误触丢失已填表单 */
    closeOnBackdrop?: boolean
    /** 默认 false：Esc 不关闭，必须点右上角关闭按钮 */
    closeOnEsc?: boolean
  }>(),
  { title: '', description: '', width: 880, closeOnBackdrop: false, closeOnEsc: false },
)

function close(): void {
  open.value = false
}

function onBackdrop(): void {
  if (props.closeOnBackdrop) close()
}

function onKeydown(event: KeyboardEvent): void {
  if (event.key === 'Escape' && props.closeOnEsc) close()
}

watch(open, (value) => {
  document.body.style.overflow = value ? 'hidden' : ''
  if (value && props.closeOnEsc) window.addEventListener('keydown', onKeydown)
  else window.removeEventListener('keydown', onKeydown)
})

onBeforeUnmount(() => {
  document.body.style.overflow = ''
  window.removeEventListener('keydown', onKeydown)
})
</script>

<template>
  <Teleport to="body">
    <Transition name="ui-modal">
      <div v-if="open" class="ui-modal-mask" @click.self="onBackdrop">
        <section
          class="ui-modal"
          :style="{ width: `${width}px` }"
          role="dialog"
          aria-modal="true"
          :aria-label="title"
        >
          <header class="ui-modal__head">
            <div>
              <h2>{{ title }}</h2>
              <p v-if="description">{{ description }}</p>
            </div>
            <button type="button" class="ui-modal__close" aria-label="关闭" @click="close">
              <svg viewBox="0 0 16 16" aria-hidden="true">
                <path d="M3.5 3.5l9 9m0-9l-9 9" />
              </svg>
            </button>
          </header>
          <div class="ui-modal__body"><slot /></div>
          <footer v-if="$slots.footer" class="ui-modal__footer"><slot name="footer" /></footer>
        </section>
      </div>
    </Transition>
  </Teleport>
</template>

<style scoped>
.ui-modal-mask {
  position: fixed;
  inset: 0;
  z-index: 120;
  display: grid;
  place-items: center;
  padding: 32px;
  /* 全屏遮罩不使用 backdrop-filter：遮罩下方背景每帧重算采样会触发整屏/弹窗闪屏，
     改用不透明度压暗，视觉几乎一致（与 2.0 同一修复）。 */
  background: rgba(4, 7, 13, 0.72);
}
.ui-modal {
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
.ui-modal__head {
  min-height: 74px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 24px;
  padding: 18px 22px;
  border-bottom: 1px solid var(--line);
}
.ui-modal__head h2 {
  font-size: 17px;
  font-weight: 680;
  letter-spacing: -0.02em;
  line-height: 1.35;
  color: var(--txt);
}
.ui-modal__head p {
  margin-top: 4px;
  color: var(--txt-3);
  font-size: 11.5px;
  line-height: 1.6;
}
.ui-modal__close {
  width: 32px;
  height: 32px;
  display: grid;
  place-items: center;
  flex: none;
  border: 1px solid transparent;
  border-radius: 8px;
  background: transparent;
  color: var(--txt-2);
  cursor: pointer;
  transition: background 150ms ease, border-color 150ms ease, color 150ms ease;
}
.ui-modal__close:hover {
  border-color: var(--line);
  background: var(--panel-2);
  color: var(--txt);
}
.ui-modal__close:focus-visible {
  outline: 2px solid var(--focus);
  outline-offset: 1px;
}
.ui-modal__close svg {
  width: 16px;
  height: 16px;
  fill: none;
  stroke: currentColor;
  stroke-width: 1.5;
  stroke-linecap: round;
}
.ui-modal__body {
  flex: 1;
  min-height: 0;
  overflow: auto;
  padding: 20px 22px;
}
.ui-modal__footer {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 9px;
  padding: 13px 22px 15px;
  border-top: 1px solid var(--line);
}
.ui-modal-enter-active,
.ui-modal-leave-active {
  transition: opacity 160ms ease;
}
.ui-modal-enter-active .ui-modal,
.ui-modal-leave-active .ui-modal {
  transition: transform 160ms var(--ease), opacity 160ms ease;
}
.ui-modal-enter-from,
.ui-modal-leave-to,
.ui-modal-enter-from .ui-modal,
.ui-modal-leave-to .ui-modal {
  opacity: 0;
}
.ui-modal-enter-from .ui-modal,
.ui-modal-leave-to .ui-modal {
  transform: translateY(8px);
}
@media (max-width: 720px) {
  .ui-modal-mask { padding: 0; place-items: end stretch; }
  .ui-modal { width: 100% !important; max-width: none; max-height: 94vh; border-radius: 16px 16px 0 0; }
}
</style>
