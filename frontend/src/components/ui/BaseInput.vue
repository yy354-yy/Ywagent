<script setup lang="ts">
/* BaseInput：label + 错误提示 + 焦点环 */
const model = defineModel<string>({ default: '' })

withDefaults(
  defineProps<{
    label?: string
    type?: 'text' | 'password'
    placeholder?: string
    error?: string
    disabled?: boolean
    autocomplete?: string
    /** 关联 datalist 的 id，用于候选提示（仍可自由输入） */
    list?: string
  }>(),
  { label: '', type: 'text', placeholder: '', error: '', disabled: false, autocomplete: 'off' },
)
</script>

<template>
  <label class="ui-field">
    <span v-if="label" class="ui-field__label">{{ label }}</span>
    <input
      v-model="model"
      class="ui-field__input"
      :class="{ 'ui-field__input--error': error }"
      :type="type"
      :placeholder="placeholder"
      :disabled="disabled"
      :autocomplete="autocomplete"
      :list="list"
    />
    <span v-if="error" class="ui-field__error">{{ error }}</span>
  </label>
</template>

<style scoped>
.ui-field {
  display: flex;
  flex-direction: column;
  gap: 5px;
}
.ui-field__label {
  font-size: 10.5px;
  letter-spacing: 0.04em;
  color: var(--txt-3);
}
.ui-field__input {
  height: 34px;
  padding: 0 11px;
  border-radius: 9px;
  border: 1px solid var(--line);
  background: rgba(0, 0, 0, 0.22);
  box-shadow: inset 0 1px 1px rgba(0, 0, 0, 0.18);
  color: var(--txt);
  font-size: 12.5px;
  font-family: var(--font-ui);
  transition: border-color 180ms var(--ease), box-shadow 180ms var(--ease),
    background 180ms var(--ease);
}
.ui-field__input:hover {
  border-color: var(--line-hi);
}
.ui-field__input:focus {
  outline: none;
  border-color: var(--acc);
  background: rgba(0, 0, 0, 0.28);
  box-shadow: 0 0 0 3px var(--acc-12), inset 0 1px 1px rgba(0, 0, 0, 0.18);
}
.ui-field__input::placeholder {
  color: var(--txt-3);
}
.ui-field__input:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}
.ui-field__input--error {
  border-color: var(--sev);
}
.ui-field__error {
  font-size: 12px;
  color: var(--sev);
}
</style>
