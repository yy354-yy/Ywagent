<script setup lang="ts">
/* 复核表单抽屉（M4-54 交互重构）：
 * 说明「复核做什么」；expectedRevision 取真实详情 revision（原来取不存在的 expectedRevision 恒为 0，
 * 提交必然冲突）；打开时先刷新详情，避免使用过期修订号。
 * 冲突 COMMON-1409 展示 ErrorState「他人已更新，请刷新后重试」+ 重新加载按钮。 */
import { computed, ref, watch } from 'vue'
import BaseDrawer from '@/components/ui/BaseDrawer.vue'
import BaseButton from '@/components/ui/BaseButton.vue'
import ErrorState from '@/components/ui/ErrorState.vue'
import { ApiClientError } from '@/api/client'
import { useIncidentStore } from '@/stores/incident'

const props = defineProps<{ incidentId: string }>()
const open = defineModel<boolean>('open', { default: false })

const incident = useIncidentStore()

const actualRootCause = ref('')
const basis = ref('')
const disposalResult = ref('')
const submitting = ref(false)
const submitError = ref('')
const conflict = ref(false)
const reloading = ref(false)

const expectedRevision = computed(
  () => incident.record?.revision ?? incident.record?.expectedRevision ?? 0,
)

watch(open, (v) => {
  if (!v) return
  actualRootCause.value = ''
  basis.value = ''
  disposalResult.value = ''
  submitError.value = ''
  conflict.value = false
  // 打开时刷新详情：拿到最新 revision，避免提交过期修订号
  void incident.load(props.incidentId)
})

const CONFLICT_CODE = 'COMMON-1409'

async function submit(): Promise<void> {
  if (!actualRootCause.value.trim() || !basis.value.trim() || !disposalResult.value.trim()) {
    submitError.value = '请填写完整：实际根因、判断依据、处置结果'
    return
  }
  if (expectedRevision.value < 1) {
    submitError.value = '还没有拿到事件的最新修订号，请关闭抽屉后刷新页面再试'
    return
  }
  submitting.value = true
  submitError.value = ''
  conflict.value = false
  try {
    await incident.submitReview(props.incidentId, {
      actualRootCause: actualRootCause.value.trim(),
      basis: basis.value.trim(),
      disposalResult: disposalResult.value.trim(),
      expectedRevision: expectedRevision.value,
    })
    // 复核成功后刷新详情，让状态/复核标记立即更新
    await incident.load(props.incidentId)
    open.value = false
  } catch (e) {
    if (e instanceof ApiClientError && e.code === CONFLICT_CODE) {
      conflict.value = true
    } else {
      submitError.value = e instanceof Error ? e.message : '提交失败'
    }
  } finally {
    submitting.value = false
  }
}

/** 冲突后重新加载详情（刷新 revision），成功后回到表单 */
async function reloadAfterConflict(): Promise<void> {
  reloading.value = true
  try {
    await incident.load(props.incidentId)
    conflict.value = false
  } finally {
    reloading.value = false
  }
}
</script>

<template>
  <BaseDrawer v-model:open="open" title="完成人工复核" :width="500">
    <template v-if="conflict">
      <ErrorState
        text="他人已更新，请刷新后重试"
        detail="提交时事件已被别人修改（修订冲突）。重新加载会取到最新修订号，再提交一次即可。"
        :retrying="reloading"
        retry-text="重新加载"
        @retry="reloadAfterConflict"
      />
    </template>
    <template v-else>
      <div class="review-form">
        <div class="rf-intro">
          <b>复核不是点一下「已恢复」</b>
          <p>
            它要求你写清楚：这次故障的实际根因是什么、依据哪些证据判断、做了哪些处置。
            提交后事件才会进入可关闭状态，这些内容也会作为后续知识沉淀。
          </p>
        </div>
        <label class="rf-field">
          <span class="rf-label">实际根因 <em>必填</em></span>
          <textarea
            v-model="actualRootCause"
            class="rf-textarea"
            rows="3"
            placeholder="例如：数据库连接池耗尽，导致订单写入超时"
          />
        </label>
        <label class="rf-field">
          <span class="rf-label">判断依据 <em>必填</em></span>
          <textarea
            v-model="basis"
            class="rf-textarea"
            rows="3"
            placeholder="引用你看到的指标、日志、时间线或规则命中结果"
          />
        </label>
        <label class="rf-field">
          <span class="rf-label">处置结果 <em>必填</em></span>
          <textarea
            v-model="disposalResult"
            class="rf-textarea"
            rows="3"
            placeholder="例如：扩容连接池并重启应用，10:42 后错误率恢复正常"
          />
        </label>
        <p v-if="submitError" class="rf-error">{{ submitError }}</p>
        <p class="rf-hint">
          本次提交携带事件修订号 <span class="mono">rev {{ expectedRevision }}</span>；
          如果别人先改了这条事件，系统会提示你重新加载，不会覆盖对方内容。
        </p>
      </div>
    </template>
    <template v-if="!conflict" #footer>
      <BaseButton @click="open = false">取消</BaseButton>
      <BaseButton type="primary" :loading="submitting" @click="submit">提交复核</BaseButton>
    </template>
  </BaseDrawer>
</template>

<style scoped>
.review-form {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.rf-intro {
  padding: 10px 12px;
  border-radius: 10px;
  border: 1px solid var(--glass-line-soft);
  background: rgba(255, 255, 255, 0.025);
}
.rf-intro b {
  display: block;
  margin-bottom: 4px;
  color: var(--txt);
  font-size: 12px;
  font-weight: 600;
}
.rf-intro p {
  margin: 0;
  color: var(--txt-3);
  font-size: 11.5px;
  line-height: 1.65;
}
.rf-field {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.rf-label {
  font-size: 12px;
  color: var(--txt-2);
}
.rf-label em {
  margin-left: 4px;
  color: var(--txt-3);
  font-size: 10px;
  font-style: normal;
}
.rf-textarea {
  padding: 8px 10px;
  border-radius: 6px;
  border: 1px solid var(--line);
  background: var(--panel-2);
  color: var(--txt);
  font-size: 12.5px;
  line-height: 1.6;
  resize: vertical;
  min-height: 64px;
}
.rf-textarea::placeholder {
  color: var(--txt-3);
}
.rf-textarea:hover {
  border-color: var(--line-hi);
}
.rf-textarea:focus {
  outline: 2px solid var(--focus);
  outline-offset: 1px;
}
.rf-error {
  font-size: 12px;
  color: var(--sev);
}
.rf-hint {
  font-size: 11.5px;
  color: var(--txt-3);
  line-height: 1.6;
}
.rf-hint .mono {
  font-family: var(--font-mono);
  color: var(--txt-2);
}
</style>
