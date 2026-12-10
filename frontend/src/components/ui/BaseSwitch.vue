/*
 * 通用滑动开关（启用/停用、显示/隐藏等二态）。
 * - 受控组件：`:model-value` 决定开关位置，`@change(next)` 由调用方发请求后刷新数据。
 * - `loading` 期间禁用点击并显示进行中；`label` 只用于读屏，可见文字请放默认插槽。
 */
<script setup lang="ts">
const props = withDefaults(
  defineProps<{
    modelValue: boolean
    disabled?: boolean
    loading?: boolean
    /** 读屏名称，例如「供应商 Qwen 启用状态」 */
    label?: string
    size?: 'sm' | 'md'
  }>(),
  { disabled: false, loading: false, label: '', size: 'md' },
)

const emit = defineEmits<{
  'update:modelValue': [value: boolean]
  change: [value: boolean]
}>()

function toggle(): void {
  if (props.disabled || props.loading) return
  emit('update:modelValue', !props.modelValue)
  emit('change', !props.modelValue)
}
</script>

<template>
  <button
    type="button"
    role="switch"
    class="ui-switch"
    :class="[`ui-switch--${size}`, { 'is-on': modelValue, 'is-busy': loading }]"
    :aria-checked="modelValue"
    :aria-label="label || (modelValue ? '已启用' : '已停用')"
    :disabled="disabled || loading"
    @click.stop="toggle"
  >
    <span class="ui-switch__track" aria-hidden="true">
      <span class="ui-switch__thumb" />
    </span>
    <span v-if="$slots.default" class="ui-switch__text"><slot /></span>
  </button>
</template>

<style scoped>
.ui-switch {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  padding: 0;
  border: 0;
  background: none;
  color: var(--txt-2, #aab6c7);
  font: inherit;
  cursor: pointer;
  border-radius: 6px;
  -webkit-tap-highlight-color: transparent;
}
.ui-switch:disabled { cursor: not-allowed; opacity: 0.55; }
.ui-switch.is-busy { cursor: progress; }
.ui-switch:focus-visible { outline: 2px solid var(--focus, #91a8cc); outline-offset: 3px; }

.ui-switch__track {
  position: relative;
  flex: none;
  width: 36px;
  height: 20px;
  border-radius: 999px;
  border: 1px solid rgba(255, 255, 255, 0.16);
  background: rgba(255, 255, 255, 0.10);
  transition: background 160ms ease, border-color 160ms ease;
}
.ui-switch__thumb {
  position: absolute;
  top: 2px;
  left: 2px;
  width: 14px;
  height: 14px;
  border-radius: 50%;
  background: #9aa6b8;
  box-shadow: 0 1px 2px rgba(0, 0, 0, 0.45);
  transition: transform 160ms ease, background 160ms ease;
}
.ui-switch.is-on .ui-switch__track {
  border-color: rgba(197, 208, 229, 0.55);
  background: linear-gradient(180deg, #d6e0f0, #b9c7dd);
}
.ui-switch.is-on .ui-switch__thumb {
  transform: translateX(16px);
  background: #202837;
}
.ui-switch__text { line-height: 1; font-size: 12px; }
.ui-switch--sm .ui-switch__track { width: 30px; height: 17px; }
.ui-switch--sm .ui-switch__thumb { width: 11px; height: 11px; }
.ui-switch--sm.is-on .ui-switch__thumb { transform: translateX(13px); }

.ui-switch.is-busy .ui-switch__thumb { animation: switch-pulse 900ms ease-in-out infinite; }
@keyframes switch-pulse { 50% { opacity: 0.45; } }

@media (prefers-reduced-motion: reduce) {
  .ui-switch__track,
  .ui-switch__thumb { transition: none; }
  .ui-switch.is-busy .ui-switch__thumb { animation: none; }
}
</style>
