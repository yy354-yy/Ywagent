<script setup lang="ts">
import { computed, inject, ref } from 'vue'
import AttachmentCard from './AttachmentCard.vue'
import { useAuthStore } from '@/stores/auth'
const props = defineProps<{ who: string; text: string; attachments?: string[]; messageId?: string; serverId?: string }>()
const lookup = inject<(id: string, index: number) => (() => void) | undefined>('chatAttachment')
const downloader = inject<(id: string, serverId: string | undefined, index: number, name: string) => (() => Promise<void>) | undefined>('chatDownload')
const file = inject<(id: string, index: number) => File | undefined>('chatFile')
const auth = useAuthStore()
const initial = computed(() => Array.from(auth.me?.displayName || auth.me?.username || props.who || '我')[0])
const downloading = ref<number | null>(null)
function opener(index: number) { return lookup?.(props.messageId ?? '', index) }
async function download(index: number, name: string) {
  if (downloading.value != null) return
  const run = downloader?.(props.messageId ?? '', props.serverId, index, name)
  if (!run) return
  downloading.value = index
  try { await run() } finally { if (downloading.value === index) downloading.value = null }
}
</script>
<template>
  <article class="user-turn">
    <div class="request">
      <div v-if="text" class="question">{{ text }}</div>
      <AttachmentCard v-for="(name,index) in attachments" :key="index" :name="name" :size="file?.(messageId ?? '',index)?.size"
        :can-preview="!!opener(index)" :can-download="!!serverId && !!downloader" :downloading="downloading === index"
        @preview="opener(index)?.()" @download="download(index, name)" />
    </div>
    <span class="user-icon" :aria-label="who">{{ initial }}</span>
  </article>
</template>
<style scoped>
.user-turn{display:flex;align-items:flex-start;align-self:flex-end;gap:12px;max-width:82%;min-width:0}
.request:has(.attachment-card){min-width:min(276px,calc(82cqw - 44px))}
.request{display:flex;flex-direction:column;align-items:flex-end;gap:8px;min-width:0}
.question{background:color-mix(in srgb,var(--brand-soft) 48%,var(--surface));border-radius:12px;padding:10px 16px;font-size:15px;line-height:25px;white-space:pre-wrap;max-width:100%;overflow-wrap:anywhere;color:var(--text)}
.user-icon{display:grid;place-items:center;border-radius:50%;width:32px;height:32px;flex:none;font-size:14px;font-weight:600;background:var(--brand-soft);color:var(--brand-text)}
@container messages (max-width:430px){.user-turn{max-width:100%;gap:8px}}
</style>
