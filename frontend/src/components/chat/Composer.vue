<script setup lang="ts">
/* 悬浮玻璃输入岛：Enter 发送 / Shift+Enter 换行；运行中发送键变为停止键
 * 新会话时与欢迎区同处居中竖列，发出首条消息后 450ms 落回底部。 */
import { nextTick, onBeforeUnmount, ref, watch } from 'vue'
import AppIcon from '@/components/icons/AppIcon.vue'
import AgentOrb from './AgentOrb.vue'
import { setComposerLift } from '@/composables/motion'

const emit = defineEmits<{ send: [text: string, files: File[], accepted: () => void]; stop: [] }>()
const props = withDefaults(defineProps<{ disabled?: boolean; busy?: boolean; centered?: boolean }>(), {
  disabled: false,
  busy: false,
  centered: false,
})
const draft = ref('')
const box = ref<HTMLTextAreaElement | null>(null)
const root = ref<HTMLElement | null>(null)

const selectedFiles = ref<File[]>([])
const fileInput = ref<HTMLInputElement | null>(null)
const fileError = ref('')
const accept = '.pdf,.docx,.xlsx,.xlsm,.png,.jpg,.jpeg,.webp,.md,.txt,.html,.htm'

function grow() {
  const el = box.value
  if (!el) return
  el.style.height = 'auto'
  el.style.height = `${Math.min(el.scrollHeight, 180)}px`
}

function onKeydown(e: KeyboardEvent) {
  if (props.disabled) return
  if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
    e.preventDefault()
    submit()
  }
}

const IMAGE_EXTS = new Set(['png', 'jpg', 'jpeg', 'webp'])

function isImageName(name: string): boolean {
  const ext = name.split('.').pop()?.toLowerCase() ?? ''
  return IMAGE_EXTS.has(ext)
}

function fileIcon(name: string): string {
  const ext = name.split('.').pop()?.toLowerCase() ?? ''
  if (ext === 'pdf') return 'doc'
  if (ext === 'xlsx' || ext === 'xlsm' || ext === 'xls') return 'table'
  return 'doc'
}

function shortName(name: string): string {
  return name.length > 18 ? name.slice(0, 7) + '…' + name.slice(-10) : name
}

/* ---- 图片本地缩略图预览（object URL 生命周期跟随文件列表） ---- */
const imageUrls = new Map<File, string>()
const lightbox = ref<{ src: string; name: string } | null>(null)

function previewUrl(f: File): string {
  let url = imageUrls.get(f)
  if (!url) {
    url = URL.createObjectURL(f)
    imageUrls.set(f, url)
  }
  return url
}

function revokeFile(f: File): void {
  const url = imageUrls.get(f)
  if (url) {
    URL.revokeObjectURL(url)
    imageUrls.delete(f)
  }
}

function revokeAll(): void {
  for (const url of imageUrls.values()) URL.revokeObjectURL(url)
  imageUrls.clear()
}

function openLightbox(f: File): void {
  lightbox.value = { src: previewUrl(f), name: f.name }
}

function closeLightbox(): void {
  lightbox.value = null
}

function onLightboxKey(e: KeyboardEvent): void {
  if (e.key === 'Escape') closeLightbox()
}

watch(lightbox, (open) => {
  if (open) window.addEventListener('keydown', onLightboxKey)
  else window.removeEventListener('keydown', onLightboxKey)
})

onBeforeUnmount(() => {
  window.removeEventListener('keydown', onLightboxKey)
  revokeAll()
})

function submit() {
  if (props.disabled) return
  const text = draft.value.trim()
  if (!text && !selectedFiles.value.length) return
  fileError.value = ''
  emit('send', text || '请分析我上传的附件', [...selectedFiles.value], () => {
    draft.value = ''
    closeLightbox()
    selectedFiles.value = []
    revokeAll()
    void nextTick(grow)
  })
}

function onFilePick(ev: Event): void {
  const input = ev.target as HTMLInputElement
  const warnings = new Set<string>()
  for (const f of Array.from(input.files ?? [])) {
    if (!accept.split(',').some(ext => f.name.toLowerCase().endsWith(ext))) warnings.add('文件格式不支持')
    else if (!f.size) warnings.add('不能添加空文件')
    else if (f.size > 20 * 1024 * 1024) warnings.add('单个文件不能超过 20 MB')
    else if (selectedFiles.value.some(x => x.name === f.name && x.size === f.size)) warnings.add('已跳过重复文件')
    else if (selectedFiles.value.length >= 6) warnings.add('最多添加 6 个文件')
    else selectedFiles.value.push(f)
  }
  fileError.value = [...warnings].join('，')
  input.value = ''
  box.value?.focus()
}

function removeFile(i: number): void {
  const [removed] = selectedFiles.value.splice(i, 1)
  if (removed) revokeFile(removed)
  if (lightbox.value && removed && lightbox.value.name === removed.name) closeLightbox()
  fileError.value = ''
}

let lastTop: number | null = null

function capturePosition() {
  lastTop = root.value?.getBoundingClientRect().top ?? null
}

async function settlePosition() {
  const el = root.value
  const previous = lastTop
  lastTop = null
  if (!el || previous === null) return
  await nextTick()
  const dy = previous - el.getBoundingClientRect().top
  if (Math.abs(dy) < 2) return
  setComposerLift(el, dy, false)
  requestAnimationFrame(() => setComposerLift(el, 0, true))
}

watch(() => props.centered, capturePosition, { flush: 'pre' })
watch(() => props.centered, () => void settlePosition(), { flush: 'post' })
</script>

<template>
  <div ref="root" class="composer" :class="{ 'is-centered': props.centered }">
    <div class="comp-island" :class="{ 'is-busy': props.busy }">
      <span class="island-sheen" aria-hidden="true" />

      <!-- 附件独立横向滚动，不挤占输入行 -->
      <div v-if="selectedFiles.length" class="comp-files">
        <div v-for="(f, i) in selectedFiles" :key="f.name + f.size" class="comp-file"
          :class="{ 'is-image': isImageName(f.name) }" :title="f.name">
          <button class="comp-file-x" type="button" title="移除" :aria-label="'移除 ' + f.name" :disabled="disabled" @click="removeFile(i)">×</button>
          <template v-if="isImageName(f.name)">
            <button
              class="comp-file-thumb"
              type="button"
              :title="'点击查看原图：' + f.name"
              :aria-label="'查看原图 ' + f.name"
              :disabled="disabled"
              @click="openLightbox(f)"
            >
              <img :src="previewUrl(f)" :alt="f.name" draggable="false" />
            </button>
            <div class="comp-file-name" :title="f.name">{{ shortName(f.name) }}</div>
          </template>
          <template v-else>
            <div class="comp-file-icon"><AppIcon :name="fileIcon(f.name)" :size="20" /></div>
            <div class="comp-file-name" :title="f.name">{{ shortName(f.name) }}</div>
          </template>
        </div>
      </div>

      <p v-if="fileError" role="alert" class="file-error">{{ fileError }}</p>
      <div class="comp-main">
        <textarea
          ref="box"
          v-model="draft"
          rows="1"
          :disabled="props.disabled"
          aria-label="向智能运维助手提问"
          placeholder="输入问题…"
          @keydown="onKeydown"
          @input="grow"
        />
      </div>
      <div class="comp-foot">
        <input ref="fileInput" type="file" multiple hidden :accept="accept" @change="onFilePick" />
        <button class="comp-plus" type="button" :disabled="disabled"
          title="添加文件（最多 6 个，每个不超过 20 MB）" @click="fileInput?.click()">
          <AppIcon name="plus" :size="17" />添加文件
        </button>
        <span v-if="!centered" class="comp-agent">
          <AgentOrb :size="16" :state="props.busy ? 'thinking' : 'idle'" />
          <span>智能运维助手</span>
          <span class="agent-route">自动路由</span>
        </span>
        <span v-if="!centered" class="comp-keys">
          <template v-if="props.busy"><i class="busy-dot" />分析运行中 · 可随时停止</template>
          <template v-else><b>Enter</b>发送<span class="sep">·</span><b>Shift Enter</b>换行</template>
        </span>
        <button
          v-if="props.busy"
          class="comp-send is-stop"
          type="button"
          title="停止本次运行"
          @click="emit('stop')"
        >
          <AppIcon name="stop" :size="13" />
        </button>
        <button
          v-else
          class="comp-send"
          type="button"
          title="发送"
          :disabled="props.disabled || (!draft.trim() && !selectedFiles.length)"
          @click="submit"
        >
          <AppIcon name="send" :size="13" />
        </button>
      </div>
    </div>

    <Teleport to="body">
      <div v-if="lightbox" class="img-lightbox" role="dialog" aria-modal="true"
        :aria-label="'图片预览 ' + lightbox.name" @click.self="closeLightbox">
        <figure class="img-lightbox-card">
          <img :src="lightbox.src" :alt="lightbox.name" draggable="false" />
          <figcaption>{{ lightbox.name }}</figcaption>
        </figure>
        <button class="img-lightbox-close" type="button" title="关闭（Esc）" aria-label="关闭图片预览" @click="closeLightbox">
          <AppIcon name="close" :size="16" />
        </button>
      </div>
    </Teleport>
  </div>
</template>
<style scoped>
.composer {
  position: relative;
  flex: none;
  z-index: 6;
  padding: 12px 26px 16px;
  pointer-events: none;
}
.composer.is-centered {
  margin-bottom: auto;
  padding: 18px 26px 0;
  background: none;
}
.comp-island {
  position: relative;
  width: 100%;
  max-width: 880px;
  margin: 0 auto;
  padding: 10px 12px 8px 14px;
  border-radius: 20px;
  border: 1px solid rgba(187, 188, 203, 0.24);
  background:
    radial-gradient(120% 90% at 12% -4%, rgba(255, 255, 255, 0.12), transparent 52%),
    radial-gradient(60% 50% at 92% 108%, rgba(137, 128, 170, 0.14), transparent 64%),
    linear-gradient(155deg, rgba(34, 42, 57, 0.92), rgba(13, 18, 27, 0.95));
  box-shadow:
    inset 0 1px 0 rgba(255, 255, 255, 0.16),
    inset 0 -1px 0 rgba(0, 0, 0, 0.55),
    0 22px 54px rgba(0, 0, 0, 0.58),
    0 2px 6px rgba(0, 0, 0, 0.44);
  backdrop-filter: blur(30px) saturate(1.2);
  -webkit-backdrop-filter: blur(30px) saturate(1.2);
  pointer-events: auto;
  transition: border-color 0.24s ease, box-shadow 0.24s ease;
}
.island-sheen {
  position: absolute;
  inset: 0;
  border-radius: inherit;
  pointer-events: none;
  background:
    radial-gradient(60% 46% at 18% 0%, rgba(255, 255, 255, 0.09), transparent 68%),
    radial-gradient(40% 30% at 92% 100%, rgba(137, 128, 170, 0.12), transparent 74%);
  mix-blend-mode: screen;
}
.comp-island:focus-within {
  border-color: rgba(145, 168, 204, 0.42);
  box-shadow:
    inset 0 1px 0 rgba(255, 255, 255, 0.12),
    0 0 0 3px rgba(145, 168, 204, 0.1),
    0 22px 52px rgba(0, 0, 0, 0.56);
}
.comp-island.is-busy {
  border-color: rgba(213, 168, 102, 0.34);
}
.comp-main { padding: 4px 5px 0; }
.comp-plus {
  display: inline-flex;
  align-items: center;
  flex: none;
  gap: 5px;
  height: 34px;
  padding: 0 11px;
  border: 1px solid var(--line);
  border-radius: 17px;
  background: var(--hover);
  color: var(--acc);
  font: 500 13px var(--font-ui);
  cursor: pointer;
}
.comp-plus:hover:not(:disabled) { background: var(--raised); border-color: var(--acc); }
.file-error { margin: 0 5px 6px; color: var(--sev); font-size: 13px; }
.comp-files { display: flex; gap: 10px; padding: 0 2px 10px; overflow-x: auto; scrollbar-width: thin; }
.comp-file {
  position: relative;
  flex: none; width: 128px; height: 68px;
  display: flex; flex-direction: column; align-items: center; justify-content: center;
  gap: 6px; padding: 8px 6px;
  border: 1px solid var(--line); border-radius: 10px;
  background: var(--panel-2, rgba(255, 255, 255, 0.03));
  font-size: 11.5px; color: var(--txt-2);
}
.comp-file-x {
  position: absolute; top: 4px; right: 6px;
  border: 0; background: transparent; color: var(--txt-3);
  cursor: pointer; font-size: 14px; line-height: 1;
}
.comp-file-x:hover { color: var(--txt); }
.comp-file-icon { color: var(--acc); }
.comp-file-name {
  max-width: 112px; text-align: center;
  overflow: hidden; text-overflow: ellipsis;
  display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical;
  word-break: break-all; line-height: 1.3;
}
.comp-file.is-image {
  width: 96px; height: 96px; padding: 0; gap: 0; overflow: hidden;
}
.comp-file.is-image .comp-file-x {
  z-index: 2; top: 4px; right: 4px;
  width: 18px; height: 18px; display: grid; place-items: center;
  border-radius: 50%; background: rgba(0, 0, 0, 0.55); color: #fff; font-size: 12px;
}
.comp-file.is-image .comp-file-x:hover { color: #fff; background: rgba(0, 0, 0, 0.75); }
.comp-file-thumb {
  position: absolute; inset: 0; width: 100%; height: 100%;
  padding: 0; border: 0; background: #0b0f16; cursor: zoom-in;
}
.comp-file-thumb img { display: block; width: 100%; height: 100%; object-fit: cover; }
.comp-file.is-image .comp-file-name {
  position: absolute; left: 0; right: 0; bottom: 0; z-index: 2; max-width: none;
  padding: 14px 6px 4px; text-align: left;
  color: #fff; font-size: 10.5px; white-space: nowrap; text-overflow: ellipsis;
  display: block; -webkit-line-clamp: unset; word-break: normal;
  background: linear-gradient(transparent, rgba(0, 0, 0, 0.72));
  pointer-events: none;
}
.img-lightbox {
  position: fixed; inset: 0; z-index: 10000; pointer-events: auto;
  display: flex; align-items: center; justify-content: center;
  padding: 32px; background: rgba(4, 8, 15, 0.82);
  backdrop-filter: blur(6px);
}
.img-lightbox-card {
  margin: 0; max-width: 92vw; max-height: 90vh;
  display: flex; flex-direction: column; align-items: center; gap: 10px;
}
.img-lightbox-card img {
  display: block; max-width: 92vw; max-height: 82vh;
  object-fit: contain; border-radius: 10px;
  box-shadow: 0 24px 80px rgba(0, 0, 0, 0.6);
  background: #0b0f16;
}
.img-lightbox-card figcaption {
  color: rgba(255, 255, 255, 0.82); font-size: 13px; max-width: 70vw;
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}
.img-lightbox-close {
  position: fixed; top: 18px; right: 22px;
  width: 36px; height: 36px; display: grid; place-items: center;
  border: 1px solid rgba(255, 255, 255, 0.25); border-radius: 50%;
  background: rgba(255, 255, 255, 0.08); color: #fff; cursor: pointer;
}
.img-lightbox-close:hover { background: rgba(255, 255, 255, 0.2); }
.comp-plus:disabled {
  opacity: 0.4;
  cursor: not-allowed;
}
textarea {
  display: block;
  width: 100%;
  min-height: 32px;
  padding: 5px 2px;
  background: none;
  border: none;
  outline: none;
  resize: none;
  color: var(--txt);
  font: 13.5px/1.65 var(--font-ui);
  scrollbar-width: thin;
}
textarea::placeholder {
  color: var(--txt-3);
}
textarea:disabled {
  cursor: not-allowed;
}
.comp-send {
  flex: none;
  width: 36px;
  height: 36px;
  border: 1px solid rgba(255, 255, 255, 0.55);
  border-radius: 50%;
  background:
    radial-gradient(circle at 32% 22%, rgba(255, 255, 255, 0.85), transparent 48%),
    linear-gradient(150deg, #e4e8ef 0%, #b3bfd1 52%, #c2bad6 100%);
  color: #070a10;
  display: grid;
  place-items: center;
  box-shadow:
    0 1px 2px rgba(0, 0, 0, 0.45),
    0 8px 22px rgba(145, 168, 204, 0.34),
    0 0 0 3px rgba(145, 168, 204, 0.09),
    inset 0 1px 0 rgba(255, 255, 255, 0.85);
  cursor: pointer;
  transition: transform 0.18s var(--ease-premium), filter 0.18s ease, box-shadow 0.18s ease;
}
.comp-send:hover {
  filter: brightness(1.06);
  box-shadow:
    0 1px 2px rgba(0, 0, 0, 0.45),
    0 10px 26px rgba(145, 168, 204, 0.42),
    0 0 0 4px rgba(145, 168, 204, 0.14),
    inset 0 1px 0 rgba(255, 255, 255, 0.9);
}
.comp-send:active {
  transform: translateY(1px) scale(0.97);
}
.comp-send:disabled {
  background: rgba(255, 255, 255, 0.07);
  border-color: rgba(187, 188, 203, 0.12);
  color: var(--txt-3);
  box-shadow: none;
  cursor: not-allowed;
}
.comp-send.is-stop {
  background: rgba(255, 255, 255, 0.06);
  border: 1px solid rgba(229, 134, 127, 0.4);
  color: var(--sev);
  box-shadow: none;
}
.comp-send.is-stop:hover {
  background: rgba(229, 134, 127, 0.14);
}
.comp-foot {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-top: 7px;
  padding: 0 2px 2px;
  font-size: 10.5px;
  color: var(--txt-3);
}
.comp-agent {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  color: var(--txt-2);
}
.agent-route {
  padding: 0 6px;
  border: 1px solid rgba(187, 188, 203, 0.12);
  border-radius: 999px;
  font-family: var(--font-mono);
  font-size: 9px;
  color: var(--txt-3);
}
.comp-keys {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  white-space: nowrap;
}
.comp-keys b {
  font-family: var(--font-mono);
  font-size: 9.5px;
  font-weight: 400;
  color: var(--txt-2);
  border: 1px solid rgba(187, 188, 203, 0.12);
  border-radius: 4px;
  padding: 0 4px;
}
.comp-keys .sep {
  opacity: 0.5;
}
.busy-dot {
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: var(--warn);
  animation: hint-pulse 1.5s ease-in-out infinite;
}
@keyframes hint-pulse {
  50% {
    opacity: 0.3;
  }
}
@media (max-width: 900px) {
  .composer {
    padding: 8px 12px 12px;
  }
  .composer.is-centered {
    padding: 14px 12px 0;
  }
  .comp-keys {
    display: none;
  }
}
@media (prefers-reduced-motion: reduce) {
  .comp-send,
  .comp-island {
    transition: none;
  }
}
.is-centered .comp-island {
  max-width: 820px;
  padding: 20px 18px 14px;
}
.comp-keys { margin-left: auto; }
.comp-foot .comp-send { margin-left: auto; }
@media (min-width: 901px) { .comp-keys + .comp-send { margin-left: 0; } }
.is-centered textarea { min-height: 58px; font-size: 16px; }
.is-centered .comp-send { width: 40px; height: 40px; }
.comp-send:disabled { opacity: .48; }
.comp-island { container-type: inline-size; }
@container (max-width: 540px) {
  .comp-foot .comp-keys { display: none; }
  .comp-foot .comp-send { margin-left: auto; }
}
@container (max-width: 345px) {
  .comp-agent { display: none; }
}
</style>
