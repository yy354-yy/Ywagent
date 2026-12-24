<script setup lang="ts">
import { computed } from 'vue'
import { CircleAlert, Download, Eye, FileArchive, FileImage, FileSpreadsheet, FileText, LoaderCircle, RotateCw } from 'lucide-vue-next'
import type { ChatFileItem } from '@/utils/chatFiles'

const props = defineProps<{
  file: ChatFileItem
  downloading?: boolean
  retryable?: boolean
}>()
const emit = defineEmits<{ preview: [file: ChatFileItem]; download: [file: ChatFileItem]; retry: [file: ChatFileItem] }>()

const icon = computed(() => {
  if (props.file.failed) return CircleAlert
  if (props.file.kind === 'image') return FileImage
  if (props.file.kind === 'excel') return FileSpreadsheet
  if (props.file.kind === 'archive') return FileArchive
  return FileText
})
const meta = computed(() => [props.file.typeLabel, props.file.sizeText].filter(Boolean).join(' · '))
const canDownload = computed(() => props.file.status === 'ready' && props.file.downloadable && !props.downloading)
const canPreview = computed(() => props.file.status === 'ready' && props.file.downloadable && !props.file.generating && !props.file.failed)
const downloadTitle = computed(() => {
  if (props.downloading) return '正在下载…'
  if (props.file.status === 'generating') return '文件生成后可下载'
  if (props.file.status === 'failed') return props.file.error || '文件生成失败，无法下载'
  if (!props.file.downloadable) return '暂无下载地址'
  return `下载 ${props.file.name}`
})
function preview() {
  if (canPreview.value) emit('preview', props.file)
}
function download() {
  if (canDownload.value) emit('download', props.file)
}
</script>

<template>
  <div class="chat-file-card" :class="[`is-${file.status}`, `kind-${file.kind}`]" :data-status="file.status" :data-kind="file.kind"
    role="group" :aria-label="`文件 ${file.name}`" :aria-busy="file.generating || undefined">
    <button type="button" class="file-open" :disabled="!canPreview"
      :aria-label="canPreview ? `预览 ${file.name}` : `${file.name} 暂不可预览`"
      :title="canPreview ? '点击在工作区预览' : '文件生成完成后可预览'" @click="preview">
      <span class="file-icon" aria-hidden="true">
        <LoaderCircle v-if="file.generating" class="spin" :size="20" />
        <component :is="icon" v-else :size="20" />
      </span>
      <span class="file-info">
        <strong class="file-name" :title="file.name">{{ file.name }}</strong>
        <span class="file-meta">
          <span v-if="meta" class="file-type">{{ meta }}</span>
          <span class="file-status" :class="`status-${file.status}`" role="status">
            <LoaderCircle v-if="file.generating" class="spin" :size="11" aria-hidden="true" />
            {{ file.statusText }}
          </span>
        </span>
      </span>
      <span v-if="canPreview" class="file-preview-hint" aria-hidden="true">
        <Eye :size="14" /><span>预览</span>
      </span>
    </button>
    <span class="file-actions">
      <button v-if="file.failed && retryable" type="button" class="icon-btn" :aria-label="`重试生成 ${file.name}`" title="重新生成" @click="emit('retry', file)">
        <RotateCw :size="16" />
      </button>
      <button type="button" class="download-btn" :disabled="!canDownload" :aria-label="`下载 ${file.name}`" :title="downloadTitle" @click="download">
        <LoaderCircle v-if="downloading" class="spin" :size="15" aria-hidden="true" />
        <Download v-else :size="15" aria-hidden="true" />
        <span>{{ downloading ? '下载中' : '下载' }}</span>
      </button>
    </span>
    <p v-if="file.failed && file.error" class="file-error" role="alert">{{ file.error }}</p>
  </div>
</template>

<style scoped>
.chat-file-card {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  align-items: center;
  gap: 10px;
  width: min(360px, 100%);
  min-width: 0;
  box-sizing: border-box;
  padding: 10px 10px 10px 12px;
  border: 1px solid var(--line);
  border-radius: 12px;
  background: var(--surface, var(--ink-surface));
  box-shadow: var(--shadow-card);
  color: var(--text-secondary, var(--txt-2));
  transition: border-color 120ms, background-color 120ms;
}
.chat-file-card:hover { border-color: var(--line-strong); }
.chat-file-card.is-failed { border-color: color-mix(in srgb, var(--danger, var(--sev)) 52%, var(--line)); }
.chat-file-card.is-generating { border-style: dashed; }
.file-open {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
  padding: 2px;
  text-align: left;
  color: inherit;
}
.file-open:enabled { cursor: pointer; }
.file-open:disabled { cursor: default; }
.file-open:enabled:hover .file-name { color: var(--brand); }
.file-preview-hint {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  flex: none;
  margin-left: auto;
  padding: 3px 6px;
  border-radius: 6px;
  font-size: 11px;
  line-height: 1;
  color: var(--brand);
  background: var(--brand-soft);
  white-space: nowrap;
}
.file-icon {
  display: grid;
  place-items: center;
  flex: none;
  width: 38px;
  height: 38px;
  border-radius: 10px;
  background: color-mix(in srgb, currentColor 10%, transparent);
  color: var(--brand);
}
.kind-excel .file-icon { color: var(--success); }
.kind-image .file-icon { color: var(--brand); }
.kind-archive .file-icon { color: var(--txt-2, var(--text-secondary)); }
.is-failed .file-icon { color: var(--danger, var(--sev)); }
.is-generating .file-icon { color: var(--warning, var(--brand)); }
.file-icon svg { width: 20px; height: 20px; stroke-width: 1.8; }
.file-info { min-width: 0; display: grid; gap: 3px; }
.file-name { font-size: 13px; line-height: 19px; font-weight: 550; color: var(--text, var(--txt)); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.file-meta { display: flex; align-items: center; flex-wrap: wrap; gap: 4px 8px; font-size: 12px; line-height: 17px; color: var(--text-muted, var(--txt-2)); min-width: 0; }
.file-type { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; max-width: 100%; }
.file-status { display: inline-flex; align-items: center; gap: 3px; white-space: nowrap; font-weight: 550; }
.status-ready { color: var(--success); }
.status-generating { color: var(--warning, var(--brand)); }
.status-failed { color: var(--danger, var(--sev)); }
.file-actions { display: inline-flex; align-items: center; gap: 4px; flex: none; }
button { font: inherit; border: 0; background: none; color: inherit; cursor: pointer; border-radius: 7px; }
button:focus-visible { outline: 2px solid var(--focus); outline-offset: 1px; }
.icon-btn { display: grid; place-items: center; width: 32px; height: 32px; }
.icon-btn:hover { background: var(--surface-muted); color: var(--brand); }
.download-btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 32px;
  padding: 0 10px;
  border: 1px solid var(--line);
  border-radius: 8px;
  font-size: 12px;
  font-weight: 550;
  line-height: 1;
  color: var(--brand);
  background: var(--surface, var(--ink-surface));
  white-space: nowrap;
}
.download-btn:enabled:hover { border-color: var(--brand); background: color-mix(in srgb, var(--brand-soft) 45%, var(--surface)); }
.download-btn:disabled { cursor: not-allowed; opacity: 0.5; color: var(--text-muted, var(--txt-2)); }
.file-error { grid-column: 1 / -1; margin: 2px 0 0; font-size: 12px; line-height: 17px; color: var(--danger, var(--sev)); overflow-wrap: anywhere; }
.spin { animation: file-spin 0.9s linear infinite; }
@keyframes file-spin { to { transform: rotate(360deg); } }
@media (prefers-reduced-motion: reduce) {
  .chat-file-card { transition: none; }
  .spin { animation: none; }
}
@container messages (max-width: 430px) {
  .chat-file-card { width: 100%; }
  .download-btn { padding: 0 8px; }
}
</style>
