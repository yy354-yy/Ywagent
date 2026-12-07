<script setup lang="ts">
/* 对话流：按消息 parts 分发到对应形态组件；空态给出真实能力问句 */
import { computed, nextTick, ref, watch } from 'vue'
import UserBubble from './UserBubble.vue'
import FactPanel from './FactPanel.vue'
import ToolLine from './ToolLine.vue'
import AiText from './AiText.vue'
import CandidateList from './CandidateList.vue'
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
  <div ref="streamEl" class="stream" role="log" aria-live="polite">
    <div class="stream-body">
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
        <p v-if="session.runNotice" role="status" class="run-notice" :class="session.runNoticeTone">
          {{ session.runNotice }}
        </p>
      </template>

      <div v-else class="empty">
        <div class="empty-mark" aria-hidden="true"><AppIcon name="sparkle" :size="20" /></div>
        <div class="empty-eyebrow">智能运维助手</div>
        <h2 class="empty-title">从一个问题开始</h2>
        <p class="empty-desc">
          回答依据来自你已授权的知识库、事件记录与数据库只读工具。问题越具体，证据链越完整。
        </p>
        <div class="suggest">
          <button
            v-for="item in SUGGESTIONS"
            :key="item.text"
            type="button"
            class="suggest-item"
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
        <p class="empty-foot">不构造无来源的指标与结论；工具不可用时如实说明缺什么。</p>
      </div>
    </div>
  </div>
</template>

<style scoped>
.stream {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 22px 26px 8px;
  overscroll-behavior: contain;
}
.stream-body {
  display: flex;
  flex-direction: column;
  gap: 18px;
  width: 100%;
  max-width: 860px;
  min-height: 100%;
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

/* 空态 */
.empty {
  margin: auto;
  width: 100%;
  max-width: 640px;
  padding: 24px 0 40px;
  text-align: center;
}
.empty-mark {
  width: 46px;
  height: 46px;
  margin: 0 auto 16px;
  display: grid;
  place-items: center;
  border-radius: 15px;
  border: 1px solid var(--glass-line);
  background: linear-gradient(150deg, rgba(255, 255, 255, 0.12), rgba(255, 255, 255, 0.03));
  box-shadow: var(--e1), var(--edge-strong);
  color: #a9c8ff;
}
.empty-eyebrow {
  font-family: var(--font-mono);
  font-size: 10.5px;
  letter-spacing: 0.2em;
  text-transform: uppercase;
  color: var(--txt-3);
}
.empty-title {
  margin-top: 8px;
  font-size: 27px;
  font-weight: 720;
  letter-spacing: -0.035em;
  color: var(--txt);
}
.empty-desc {
  max-width: 460px;
  margin: 9px auto 0;
  font-size: 12.5px;
  line-height: 1.7;
  color: var(--txt-2);
}
.suggest {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 8px;
  margin-top: 24px;
  text-align: left;
}
.suggest-item {
  display: flex;
  align-items: center;
  gap: 10px;
  min-height: 58px;
  padding: 10px 12px;
  border-radius: 13px;
  border: 1px solid var(--glass-line-soft);
  background: rgba(255, 255, 255, 0.028);
  box-shadow: var(--edge);
  text-align: left;
  transition: border-color 0.22s ease, background 0.22s ease, transform 0.22s var(--ease-premium);
}
.suggest-item:hover {
  border-color: rgba(76, 141, 255, 0.34);
  background: rgba(76, 141, 255, 0.08);
  transform: translateY(-1px);
}
.si-ico {
  flex: none;
  width: 30px;
  height: 30px;
  display: grid;
  place-items: center;
  border-radius: 9px;
  border: 1px solid var(--line);
  background: rgba(0, 0, 0, 0.22);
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
}
.suggest-item:hover .si-arrow {
  color: var(--acc);
}
.empty-foot {
  margin-top: 20px;
  font-size: 11px;
  color: var(--txt-3);
}
@media (max-width: 980px) {
  .suggest {
    grid-template-columns: 1fr;
  }
}
@media (max-width: 900px) {
  .stream {
    padding: 16px 14px 6px;
  }
  .empty-title {
    font-size: 23px;
  }
}
</style>
