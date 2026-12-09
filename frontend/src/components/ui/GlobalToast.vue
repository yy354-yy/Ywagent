<template>
  <Teleport to="body">
    <div class="toast-stack" aria-live="polite">
      <TransitionGroup name="toast">
        <div
          v-for="t in store.items"
          :key="t.id"
          class="toast-item"
          :class="t.kind"
          role="status"
        >
          <span class="toast-icon" aria-hidden="true">
            <svg v-if="t.kind === 'success'" viewBox="0 0 16 16" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round">
              <path d="M3 8.5l3.5 3.5L13 4.5" />
            </svg>
            <svg v-else viewBox="0 0 16 16" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round">
              <path d="M8 3v6M8 12.5v.5" />
            </svg>
          </span>
          <span class="toast-text">{{ t.text }}</span>
          <button type="button" class="toast-close" aria-label="关闭提示" @click="store.dismiss(t.id)">
            <svg viewBox="0 0 16 16" width="12" height="12" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" aria-hidden="true">
              <path d="M3.5 3.5l9 9m0-9l-9 9" />
            </svg>
          </button>
        </div>
      </TransitionGroup>
    </div>
  </Teleport>
</template>

<script setup lang="ts">
import { useToastStore } from '@/stores/toast'

const store = useToastStore()
</script>

<style scoped>
.toast-stack {
  position: fixed;
  top: 72px;
  right: 24px;
  z-index: 300;
  display: flex;
  flex-direction: column;
  gap: 10px;
  align-items: flex-end;
  pointer-events: none;
}
.toast-item {
  pointer-events: auto;
  display: flex;
  align-items: center;
  gap: 10px;
  max-width: 420px;
  padding: 10px 14px;
  border-radius: 12px;
  border: 1px solid var(--glass-border);
  /* 同 .menu-pop：固定定位的浮层不再用 backdrop-filter，避免背景漂移时每帧重算采样 */
  background: rgba(22, 28, 39, 0.96);
  backdrop-filter: none;
  -webkit-backdrop-filter: none;
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.10), 0 12px 40px rgba(0, 0, 0, 0.45);
  font-size: 13px;
  color: var(--txt);
}
.toast-item.success .toast-icon {
  color: var(--ok);
}
.toast-item.error {
  border-color: rgba(242, 119, 122, 0.4);
}
.toast-item.error .toast-icon {
  color: var(--sev);
}
.toast-text {
  min-width: 0;
  word-break: break-all;
}
.toast-close {
  flex: none;
  display: grid;
  place-items: center;
  width: 22px;
  height: 22px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--txt-3);
  cursor: pointer;
  transition: background 150ms var(--ease), color 150ms var(--ease);
}
.toast-close:hover {
  background: var(--raised);
  color: var(--txt);
}
.toast-enter-active,
.toast-leave-active {
  transition: opacity 220ms var(--ease), transform 220ms var(--ease);
}
.toast-enter-from {
  opacity: 0;
  transform: translateX(24px);
}
.toast-leave-to {
  opacity: 0;
  transform: translateY(-8px) scale(0.98);
}
</style>
