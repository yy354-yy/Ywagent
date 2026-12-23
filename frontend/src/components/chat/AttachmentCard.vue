<script setup lang="ts">
import { computed } from 'vue'
import { CircleAlert, Download, Eye, FileImage, FileSpreadsheet, FileText, LoaderCircle, RotateCw, X } from 'lucide-vue-next'

const props = defineProps<{
  name: string
  size?: number
  canPreview?: boolean
  canDownload?: boolean
  downloading?: boolean
  removable?: boolean
  disabled?: boolean
  retryable?: boolean
  error?: string
  status?: string
  uploading?: boolean
  percent?: number
  truncated?: boolean
}>()
const emit = defineEmits<{ preview: []; download: []; retry: []; remove: [] }>()
const ext = computed(() => /\.([^.]+)$/.exec(props.name)?.[1].toUpperCase() ?? '文件')
const image = computed(() => ['PNG', 'JPG', 'JPEG', 'WEBP'].includes(ext.value))
const excel = computed(() => ['XLSX', 'XLSM'].includes(ext.value))
const sizeText = computed(() => {
  const n = props.size
  if (n == null) return ''
  return n < 1024 ? `${n} B` : n < 1048576 ? `${(n / 1024).toFixed(1)} KB` : `${(n / 1048576).toFixed(1)} MB`
})
</script>

<template>
  <div class="attachment-card" :class="{ failed: error }">
    <button type="button" class="open-file" :disabled="!canPreview"
      :title="canPreview ? name : name + ' · 暂无可预览的原件'" :aria-label="canPreview ? `预览 ${name}` : name"
      @click="emit('preview')">
      <span class="icon" :data-type="ext" aria-hidden="true">
        <CircleAlert v-if="error" /><FileImage v-else-if="image" /><FileSpreadsheet v-else-if="excel" /><FileText v-else />
      </span>
      <span class="info">
        <strong>{{ name }}</strong>
        <span class="meta">{{ ext }}<template v-if="sizeText"> · {{ sizeText }}</template>
          <span v-if="status" role="status"> · {{ status }}<template v-if="uploading && percent != null"> {{ percent }}%</template></span>
          <span v-if="truncated"> · 仅发送部分内容</span>
        </span>
      </span>
      <Eye v-if="canPreview && !removable" :size="16" aria-hidden="true" />
    </button>
    <button v-if="canDownload" class="action" type="button" :title="downloading ? '正在下载…' : `下载 ${name}`"
      :aria-label="downloading ? `正在下载 ${name}` : `下载 ${name}`" :disabled="downloading" @click="emit('download')">
      <LoaderCircle v-if="downloading" class="spin" :size="16" /><Download v-else :size="16" />
    </button>
    <button v-if="error && retryable" class="action" type="button" title="重试" :aria-label="`重试 ${name}`" :disabled="disabled" @click="emit('retry')"><RotateCw :size="16" /></button>
    <button v-if="removable" class="action" type="button" title="移除" :aria-label="`移除 ${name}`" :disabled="disabled" @click="emit('remove')"><X :size="16" /></button>
    <progress v-if="uploading" max="100" :value="percent" :aria-label="`上传 ${name}`" />
    <div v-if="error" class="reason" role="alert">{{ error }}</div>
  </div>
</template>

<style scoped>
.attachment-card {
  position: relative; display: flex; flex-wrap: wrap; align-items: center; align-content: center;
  flex: none; width: min(276px, 100%); min-width: 0; min-height: 60px; box-sizing: border-box;
  padding: 8px 6px 8px 10px; border: 1px solid var(--line); border-radius: 12px;
  background: var(--surface, var(--ink-surface)); box-shadow: var(--shadow-card); color: var(--text-secondary, var(--txt-2));
  transition: border-color 120ms;
}
.attachment-card:has(button:enabled:hover) { border-color: var(--line-strong) }
.attachment-card.failed { border-color: color-mix(in srgb, var(--danger) 56%, var(--line)) }
button { display: flex; align-items: center; border: 0; padding: 0; background: none; color: inherit; border-radius: 6px; cursor: pointer; font: inherit }
button:disabled { cursor: default }
button:focus-visible { outline: 2px solid var(--focus); outline-offset: 1px }
.open-file { flex: 1; min-width: 0; gap: 10px; text-align: left; padding-right: 6px }
.open-file:disabled { opacity: 1 }
.action { flex: none; width: 32px; height: 32px; justify-content: center }
.action:enabled:hover { background: var(--surface-muted); color: var(--brand) }
.action:disabled { opacity: .45 }
.icon { flex: none; display: grid; place-items: center; width: 36px; height: 36px; border-radius: 9px; background: color-mix(in srgb, currentColor 10%, transparent) }
.icon svg { width: 20px; height: 20px; stroke-width: 1.8 }
.icon[data-type=DOCX] { color: var(--brand) }
.icon[data-type=XLSX], .icon[data-type=XLSM] { color: var(--success) }
.icon[data-type=PDF], .failed .icon, .reason { color: var(--danger, var(--sev)) }
.info { min-width: 0; flex: 1; display: grid; gap: 2px }
.info strong, .meta { white-space: nowrap; text-overflow: ellipsis; overflow: hidden }
.info strong { font-size: 13px; line-height: 19px; font-weight: 550; color: var(--text, var(--txt)) }
.open-file:enabled:hover strong { color: var(--brand) }
.meta, .reason { font-size: 12px; line-height: 17px }
.reason { flex-basis: 100%; margin-top: 4px; overflow-wrap: anywhere }
progress { position: absolute; bottom: 1px; width: calc(100% - 20px); height: 3px; accent-color: var(--brand) }
.spin { animation: attachment-spin 0.9s linear infinite }
@keyframes attachment-spin { to { transform: rotate(360deg) } }
@media (prefers-reduced-motion: reduce) { .attachment-card { transition: none } .spin { animation: none } }
</style>
