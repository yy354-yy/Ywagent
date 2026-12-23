<script setup lang="ts">
/* 全局「智能体自主查询」策略（智能体配置 → 全局配置）。
 * GET/PUT /api/v1/assistant/free-query-policy，raw snake_case + CAS expected_revision。
 * 保存后立即生效，无需发布；校验规则与后端 COMMON-0422 对齐。 */
import { computed, onMounted, reactive, ref } from 'vue'
import { useToastStore } from '@/stores/toast'
import BaseButton from '@/components/ui/BaseButton.vue'
import BaseInput from '@/components/ui/BaseInput.vue'
import BaseSwitch from '@/components/ui/BaseSwitch.vue'
import ErrorState from '@/components/ui/ErrorState.vue'
import { fetchFreeQueryPolicy, saveFreeQueryPolicy } from '@/api/endpoints'
import { ApiClientError } from '@/api/client'
import type { FreeQueryPolicyDto } from '@/api/types'
import {
  FREE_QUERY_DEFAULTS,
  buildFreeQueryPayload,
  hydrateFreeQueryForm,
  validateFreeQueryForm,
  type FreeQueryForm,
} from '@/utils/freeQueryPolicy'

const toast = useToastStore()

const loading = ref(false)
const saving = ref(false)
const loadError = ref('')
const error = ref('')
const revision = ref(0)
const updatedAt = ref<string | null>(null)
const updatedBy = ref<string | null>(null)
const form = reactive<FreeQueryForm>(hydrateFreeQueryForm(null))

const [rowsMin, rowsMax] = FREE_QUERY_DEFAULTS.maxRowsRange
const [timeoutMin, timeoutMax] = FREE_QUERY_DEFAULTS.timeoutRange

const updatedText = computed(() => {
  if (!updatedAt.value && !updatedBy.value) return ''
  const when = updatedAt.value ? updatedAt.value.replace('T', ' ').slice(0, 19) : '—'
  return `${when}${updatedBy.value ? ` · ${updatedBy.value}` : ''}`
})

function message(e: unknown, fallback: string): string {
  return e instanceof Error ? e.message : fallback
}

function apply(dto: FreeQueryPolicyDto): void {
  Object.assign(form, hydrateFreeQueryForm(dto))
  revision.value = Number.isFinite(Number(dto.revision)) ? Number(dto.revision) : 0
  updatedAt.value = dto.updated_at ?? null
  updatedBy.value = dto.updated_by ?? null
}

async function load(): Promise<void> {
  loading.value = true
  loadError.value = ''
  try {
    const dto = await fetchFreeQueryPolicy()
    apply(dto)
    error.value = ''
  } catch (e) {
    loadError.value = message(e, '自主查询策略加载失败')
  } finally {
    loading.value = false
  }
}

async function save(): Promise<void> {
  error.value = ''
  const invalid = validateFreeQueryForm(form)
  if (invalid) {
    error.value = invalid
    return
  }
  let payload
  try {
    payload = buildFreeQueryPayload(form, revision.value)
  } catch (e) {
    error.value = message(e, '配置校验失败')
    return
  }
  saving.value = true
  try {
    const dto = await saveFreeQueryPolicy(payload)
    apply(dto)
    toast.success('已保存，立即生效')
  } catch (e) {
    if (e instanceof ApiClientError && e.code === 'COMMON-1409') {
      toast.error('配置已被他人修改，已重新加载')
      await load()
      return
    }
    error.value = message(e, '保存失败')
  } finally {
    saving.value = false
  }
}

onMounted(load)
</script>

<template>
  <section class="card">
    <header class="card-head">
      <div>
        <h3 class="card-title">智能体自主查询策略</h3>
        <p class="hint">全局生效，保存后立即生效，无需发布；关闭后所有数据源拒绝智能体自主查询。</p>
      </div>
      <span v-if="updatedText" class="meta">最近更新：{{ updatedText }}</span>
    </header>

    <ErrorState v-if="loadError" :text="loadError" @retry="load" />

    <form v-else class="policy" @submit.prevent="save">
      <div class="switch-row">
        <BaseSwitch
          v-model="form.enabled"
          label="允许智能体自主查询（只读）"
          :disabled="loading || saving"
        >
          允许智能体自主查询（只读）
        </BaseSwitch>
        <p v-if="!form.enabled" class="warn" role="status">关闭后所有数据源均拒绝智能体自主查询</p>
      </div>

      <div class="form-grid">
        <div class="wide">
          <BaseInput
            v-model="form.blockedTables"
            label="禁止访问的表（逗号或换行分隔，支持 table 或 schema.table）"
            placeholder="如：audit_log, public.secrets"
            :disabled="loading || saving"
          />
          <p class="field-hint">最多 {{ FREE_QUERY_DEFAULTS.maxBlockedTables }} 项；每个名称须为 table 或 schema.table，不区分大小写去重。</p>
        </div>
        <BaseInput
          v-model="form.maxRows"
          :label="`单次查询行数上限（${rowsMin}–${rowsMax}）`"
          placeholder="200"
          :disabled="loading || saving"
        />
        <BaseInput
          v-model="form.timeoutSeconds"
          :label="`查询超时（${timeoutMin}–${timeoutMax} 秒）`"
          placeholder="10"
          :disabled="loading || saving"
        />
      </div>

      <p v-if="error" class="err" role="alert">{{ error }}</p>

      <div class="actions">
        <BaseButton
          type="primary"
          :loading="saving"
          :disabled="loading || saving"
          @click="save"
        >
          保存
        </BaseButton>
      </div>
    </form>
  </section>
</template>

<style scoped>
.card {
  border: 1px solid var(--line-strong);
  border-radius: 16px;
  padding: 16px 18px;
  background: linear-gradient(180deg, rgba(255, 255, 255, 0.035), rgba(255, 255, 255, 0) 32%), rgba(14, 19, 23, 0.58);
  box-shadow: var(--edge), var(--e1);
  background-clip: padding-box;
}
.card-head {
  display: flex;
  align-items: flex-start;
  flex-wrap: wrap;
  justify-content: space-between;
  gap: 12px 16px;
  margin-bottom: 14px;
}
.card-title {
  margin: 0 0 4px;
  font-size: 14px;
  font-weight: 620;
  letter-spacing: -0.01em;
}
.hint {
  color: var(--txt-3);
  font-size: 11.5px;
  line-height: 1.65;
  margin: 0;
  max-width: 880px;
}
.meta {
  color: var(--txt-3);
  font-size: 11.5px;
  white-space: nowrap;
}
.policy { display: flex; flex-direction: column; gap: 16px; }
.switch-row { display: flex; flex-direction: column; gap: 6px; }
.warn {
  margin: 0;
  color: var(--warn, #e3bd78);
  font-size: 12px;
  line-height: 1.5;
}
.form-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 14px 16px;
}
.wide { grid-column: 1 / -1; }
.field-hint {
  margin: 5px 0 0;
  color: var(--txt-3);
  font-size: 11px;
  line-height: 1.55;
}
.err {
  margin: 0;
  color: var(--sev);
  font-size: 12px;
  line-height: 1.5;
}
.actions { display: flex; justify-content: flex-end; gap: 8px; }
@media (max-width: 700px) {
  .form-grid { grid-template-columns: 1fr; }
}
</style>
