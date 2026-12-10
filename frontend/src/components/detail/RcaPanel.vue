<script setup lang="ts">
/* 根因结论：结论正文 + 判定/证据等级 + 支持与缺失清单 + 复核入口 */
import { computed } from 'vue'
import AppIcon from '@/components/icons/AppIcon.vue'
import type { RcaResult } from '@/api/types'
import { EVIDENCE_STATE_LABELS, labelOf } from '@/utils/labels'

const props = defineProps<{ rca: RcaResult }>()
const emit = defineEmits<{ review: [] }>()

const missing = computed(() => props.rca.items.filter((it) => it.state === 'MISSING').length)
const tone = computed(() => (missing.value > 0 ? 'warn' : 'ok'))
/** 既没有事实卡、也没有复核结论时，不展示空字段，直接说明下一步 */
const empty = computed(
  () => props.rca.items.length === 0 && !props.rca.analysisRun && props.rca.conclusion.startsWith('尚未生成'),
)
</script>

<template>
  <div class="rca">
    <div v-if="empty" class="rca-empty">
      <b>尚未生成根因分析</b>
      <p>
        这条事件还没有分析事实卡。你可以直接完成人工复核：把实际根因、判断依据和处置结果写下来，
        平台会把它作为这次故障的结论保存。
      </p>
      <button class="recheck" type="button" @click="emit('review')">
        <AppIcon name="check" :size="13" />填写复核结论
      </button>
    </div>
    <template v-else>
      <p class="narrative">{{ props.rca.conclusion }}</p>

      <div class="verdict" :class="`is-${tone}`">
        <span class="v-main"><i />{{ props.rca.verdict }}</span>
        <span class="v-sub">证据等级 <b>{{ props.rca.evidenceLevel }}</b><template v-if="missing"> · {{ missing }} 项缺失</template></span>
      </div>

      <template v-if="props.rca.items.length">
        <div class="ev-head">
          <span>证据支持 / 缺失清单</span>
          <span class="mono">{{ props.rca.items.length }} 项</span>
        </div>
        <div class="ev-list">
          <div v-for="(it, i) in props.rca.items" :key="i" class="ev-row">
            <span class="ev-st" :class="{ miss: it.state === 'MISSING' }">
              <i />{{ labelOf(EVIDENCE_STATE_LABELS, it.state) }}
            </span>
            <span class="ev-nm">{{ it.name }}</span>
            <span class="ev-meta mono">{{ it.meta }}</span>
          </div>
        </div>
      </template>

      <div class="meta-grid">
        <div v-if="props.rca.rule && props.rca.rule !== '—'" class="meta-cell">
          <span class="k">命中规则</span>
          <span class="v mono">{{ props.rca.rule }}</span>
        </div>
        <div class="meta-cell">
          <span class="k">分析 / 复核来源</span>
          <span class="v mono">{{ props.rca.analysisRun || '—' }}</span>
        </div>
      </div>

      <button class="recheck" type="button" @click="emit('review')">
        <AppIcon name="refresh" :size="13" />填写复核结论
      </button>
    </template>
  </div>
</template>

<style scoped>
.rca {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.rca-empty {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 14px;
  border: 1px dashed var(--line);
  border-radius: 10px;
  background: rgba(255, 255, 255, 0.02);
}
.rca-empty b {
  color: var(--txt);
  font-size: 12.5px;
  font-weight: 600;
}
.rca-empty p {
  margin: 0;
  color: var(--txt-3);
  font-size: 11.5px;
  line-height: 1.7;
}
.narrative {
  padding-left: 13px;
  border-left: 2px solid var(--acc);
  font-size: 13px;
  line-height: 1.78;
  color: var(--txt-strong);
}
.verdict {
  padding: 10px 12px;
  border-radius: 10px;
  border: 1px solid var(--line);
  background: rgba(255, 255, 255, 0.03);
}
.verdict.is-warn {
  border-color: rgba(226, 163, 54, 0.28);
  background: rgba(226, 163, 54, 0.06);
}
.verdict.is-ok {
  border-color: rgba(122, 205, 176, 0.24);
  background: rgba(122, 205, 176, 0.05);
}
.v-main {
  display: flex;
  align-items: center;
  gap: 7px;
  font-size: 12.5px;
  font-weight: 620;
  color: var(--txt);
}
.v-main i {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--txt-3);
}
.verdict.is-warn .v-main i {
  background: var(--warn);
}
.verdict.is-ok .v-main i {
  background: var(--ok);
}
.v-sub {
  display: block;
  margin-top: 3px;
  font-size: 10.5px;
  color: var(--txt-2);
}
.v-sub b {
  font-family: var(--font-mono);
  font-weight: 500;
  color: var(--txt);
}
.ev-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  font-size: 10px;
  letter-spacing: 0.08em;
  color: var(--txt-3);
}
.ev-list {
  border-top: 1px solid var(--line);
}
.ev-row {
  display: flex;
  align-items: baseline;
  gap: 9px;
  padding: 6px 0;
  border-bottom: 1px solid rgba(255, 255, 255, 0.045);
  font-size: 11.5px;
}
.ev-row:last-child {
  border-bottom: 0;
}
.ev-st {
  flex: none;
  display: inline-flex;
  align-items: center;
  gap: 4px;
  width: 62px;
  font-size: 10.5px;
  color: #a4e0cb;
}
.ev-st i {
  width: 4px;
  height: 4px;
  border-radius: 50%;
  background: var(--ok);
}
.ev-st.miss {
  color: #efb95f;
}
.ev-st.miss i {
  background: var(--warn);
}
.ev-nm {
  color: var(--txt);
}
.ev-meta {
  margin-left: auto;
  font-size: 9.5px;
  color: var(--txt-3);
  white-space: nowrap;
}
.meta-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 8px;
}
.meta-cell {
  display: flex;
  flex-direction: column;
  gap: 3px;
  padding: 8px 10px;
  border-radius: 9px;
  border: 1px solid var(--line);
  background: rgba(0, 0, 0, 0.18);
}
.meta-cell .k {
  font-size: 9.5px;
  letter-spacing: 0.06em;
  color: var(--txt-3);
}
.meta-cell .v {
  font-size: 10px;
  color: var(--txt-2);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.recheck {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  height: 32px;
  margin-top: 2px;
  border-radius: 9px;
  border: 1px solid var(--line);
  background: rgba(255, 255, 255, 0.035);
  color: var(--txt-2);
  font-size: 11.5px;
}
.recheck:hover {
  border-color: var(--line-strong);
  background: rgba(255, 255, 255, 0.07);
  color: var(--txt);
}
</style>
