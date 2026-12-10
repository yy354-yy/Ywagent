<script setup lang="ts">
/* 对话流：按消息 parts 分发到对应形态组件；空态给出真实能力问句
 * 渲染原则：普通问答是 Markdown 正文；只有真实结构化数据（事实卡/候选）才卡片化。 */
import { computed, nextTick, ref, watch } from 'vue'
import UserBubble from './UserBubble.vue'
import FactPanel from './FactPanel.vue'
import ToolLine from './ToolLine.vue'
import AiText from './AiText.vue'
import CandidateList from './CandidateList.vue'
import AgentOrb from './AgentOrb.vue'
import AppIcon from '@/components/icons/AppIcon.vue'
import { useSessionStore } from '@/stores/session'

const session = useSessionStore()
const emit = defineEmits<{
  selectCandidate: [setId: string, index: number]
  suggest: [text: string]
}>()
const streamEl = ref<HTMLElement | null>(null)

/** 最后一条 AI 文本长度：流式增量时也触发滚动 */
const lastTextLen = computed(() => {
  const last = session.messages.at(-1)
  return last?.parts.reduce((n, p) => n + (p.kind === 'ai' ? p.text.length : 0), 0) ?? 0
})
const noticeLen = computed(() => session.runNotice.length)

/** 运行中且还没有任何流式正文：显示球体思考态，而不是空白等待 */
const thinking = computed(() => {
  if (session.runStatus !== 'running') return false
  const last = session.messages.at(-1)
  const streaming = last?.parts.some((p) => p.kind === 'ai' && p.streaming && p.text.length > 0)
  return !streaming
})

watch([() => session.messages.length, lastTextLen, noticeLen], async () => {
  const el = streamEl.value
  if (!el) return
  const nearBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 180
  if (!nearBottom) return
  await nextTick()
  el.scrollTop = el.scrollHeight
})

/** 空态推荐问句：都对应已授权的知识库、事件或数据源工具 */
const SUGGESTIONS = [
  { icon: 'table', text: '这个库有哪些表？', hint: '数据库只读工具' },
  { icon: 'alert', text: '最近的未恢复事件有哪些？', hint: '事件中心' },
  { icon: 'doc', text: '运维手册里怎么处理数据库连接告警？', hint: '知识库检索' },
  { icon: 'activity', text: '帮我分析当前 Redis 连接数偏高，可能是什么原因？', hint: '根因分析' },
]
</script>

<template>
  <div ref="streamEl" class="stream" :class="{ 'is-empty': !session.messages.length }" role="log" aria-live="polite">
    <div class="stream-body" :class="{ 'is-empty': !session.messages.length }">
      <template v-if="session.messages.length">
        <template v-for="msg in session.messages" :key="msg.id">
          <template v-for="(part, i) in msg.parts" :key="i">
            <UserBubble v-if="part.kind === 'user'" :who="part.who" :text="part.text" />
            <ToolLine v-else-if="part.kind === 'tool'" :tool="part.tool" />
            <FactPanel v-else-if="part.kind === 'facts'" :card="part.card" />
            <AiText
              v-else-if="part.kind === 'ai'"
              :text="part.text"
              :streaming="part.streaming"
              :citations="part.citations"
            />
            <CandidateList
              v-else-if="part.kind === 'candidates'"
              :set="part.set"
              :chosen-index="part.chosenIndex"
              :remain-ms="part.remainMs"
              @select="(id, index) => emit('selectCandidate', id, index)"
            />
          </template>
        </template>

        <div v-if="thinking" class="thinking" role="status">
          <AgentOrb :size="20" state="thinking" />
          <span>正在检索证据并组织回答…</span>
        </div>

        <p v-if="session.runNotice" role="status" class="run-notice" :class="session.runNoticeTone">
          {{ session.runNotice }}
        </p>
      </template>

      <div v-else class="empty">
        <AgentOrb :size="72" state="idle" class="empty-orb" />
        <div class="empty-eyebrow">PEARL OPS · 智能运维助手</div>
        <h2 class="empty-title">从一个问题开始</h2>
        <p class="empty-desc">
          回答依据来自你已授权的知识库、事件记录与数据库只读工具。问题越具体，证据链越完整。
        </p>
        <div class="suggest">
          <button
            v-for="item in SUGGESTIONS"
            :key="item.text"
            type="button"
            class="suggest-item lift"
            @click="emit('suggest', item.text)"
          >
            <span class="si-ico"><AppIcon :name="item.icon" :size="15" /></span>
            <span class="si-body">
              <span class="si-text">{{ item.text }}</span>
              <span class="si-hint">{{ item.hint }}</span>
            </span>
            <AppIcon class="si-arrow" name="chevronRight" :size="13" />
          </button>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.stream {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 26px 26px 150px;
  overscroll-behavior: contain;
}
/* 空态：欢迎区与输入岛组成一条居中竖列（输入岛在 ChatView 中紧随其后）。
 * margin-top:auto 与输入岛的 margin-bottom:auto 平分剩余空间，
 * 因此欢迎区多高都不会被输入岛压住。 */
.stream.is-empty {
  flex: 0 1 auto;
  margin-top: auto;
  padding: 18px 26px 8px;
  overflow: visible;
}
.stream-body {
  display: flex;
  flex-direction: column;
  gap: 18px;
  width: 100%;
  max-width: 880px;
  min-height: 100%;
  margin: 0 auto;
}
.stream-body.is-empty {
  min-height: 0;
  justify-content: flex-start;
  padding-top: 0;
}
.stream-body.is-empty .empty {
  margin: 0 auto;
}
.run-notice {
  margin: 0;
  padding-left: 12px;
  border-left: 2px solid var(--line-strong);
  color: var(--txt-2);
  font-size: 12.5px;
  line-height: 1.6;
}
.run-notice.warn {
  border-color: var(--warn);
  color: var(--warn);
}
.run-notice.error {
  border-color: var(--sev);
  color: var(--sev);
}

/* 思考态：球体 + 一句话，不伪造进度百分比 */
.thinking {
  display: flex;
  align-items: center;
  gap: 10px;
  color: var(--txt-3);
  font-size: 12px;
  animation: thinking-in 0.35s var(--ease-premium) both;
}
@keyframes thinking-in {
  from {
    opacity: 0;
    transform: translateY(4px);
  }
  to {
    opacity: 1;
    transform: none;
  }
}

/* 空态 */
.empty {
  margin: auto;
  width: 100%;
  max-width: 660px;
  padding: 0;
  text-align: center;
}
.empty-orb {
  margin-bottom: 14px;
  animation: orb-in 0.6s var(--ease-premium) both;
}
@keyframes orb-in {
  from {
    opacity: 0;
    transform: scale(0.86);
  }
  to {
    opacity: 1;
    transform: none;
  }
}
.empty-eyebrow {
  font-family: var(--font-mono);
  font-size: 10px;
  letter-spacing: 0.22em;
  text-transform: uppercase;
  color: var(--txt-3);
}
.empty-title {
  margin-top: 6px;
  font-size: 30px;
  font-weight: 700;
  letter-spacing: -0.035em;
  color: var(--txt);
}
.empty-desc {
  max-width: 470px;
  margin: 8px auto 0;
  font-size: 12.5px;
  line-height: 1.72;
  color: var(--txt-2);
}
.suggest {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 8px;
  margin-top: 14px;
  text-align: left;
}
.suggest-item {
  display: flex;
  align-items: center;
  gap: 10px;
  min-height: 56px;
  padding: 10px 12px;
  border-radius: 14px;
  border: 1px solid rgba(187, 188, 203, 0.15);
  background:
    radial-gradient(120% 100% at 10% 0%, rgba(255, 255, 255, 0.07), transparent 60%),
    linear-gradient(155deg, rgba(255, 255, 255, 0.045), rgba(255, 255, 255, 0.012));
  box-shadow:
    inset 0 1px 0 rgba(255, 255, 255, 0.09),
    0 10px 26px rgba(0, 0, 0, 0.26);
  backdrop-filter: blur(18px) saturate(1.12);
  -webkit-backdrop-filter: blur(18px) saturate(1.12);
  text-align: left;
  transition: border-color 0.18s ease, background 0.18s ease, transform 0.18s var(--ease-premium);
}
.suggest-item:hover {
  border-color: rgba(145, 168, 204, 0.34);
  background: rgba(145, 168, 204, 0.075);
  transform: translateY(-1px);
}
.si-ico {
  flex: none;
  width: 32px;
  height: 32px;
  display: grid;
  place-items: center;
  border-radius: 10px;
  border: 1px solid rgba(187, 188, 203, 0.12);
  background: rgba(0, 0, 0, 0.24);
  color: var(--txt-2);
}
.si-body {
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 3px;
}
.si-text {
  font-size: 12.5px;
  color: var(--txt);
  line-height: 1.45;
}
.si-hint {
  font-family: var(--font-mono);
  font-size: 9.5px;
  letter-spacing: 0.08em;
  color: var(--txt-3);
}
.si-arrow {
  flex: none;
  margin-left: auto;
  color: var(--txt-3);
  transition: color 0.18s ease;
}
.suggest-item:hover .si-arrow {
  color: var(--acc);
}
@media (max-width: 980px) {
  .suggest {
    grid-template-columns: 1fr;
  }
}
@media (max-width: 900px) {
  .stream {
    padding: 18px 14px 6px;
  }
  .stream.is-empty {
    padding: 14px 14px 8px;
  }
  .empty-title {
    font-size: 25px;
  }
}
@media (max-height: 600px) {
  .suggest {
    display: none;
  }
}
</style>
