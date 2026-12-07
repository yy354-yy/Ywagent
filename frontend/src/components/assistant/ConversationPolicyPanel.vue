<script setup lang="ts">
/* 对话策略面板（原「对话管理」页的默认策略，已并入「智能体配置」）。
 * 字段目录由后端 /assistant/conversation-policy/schema 生成；
 * 保存走 PUT /assistant/config（全量字段 + conversation_policy + CAS），
 * 发布后才会进入活动快照并影响运行时。 */
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useToastStore } from '@/stores/toast'
import BaseButton from '@/components/ui/BaseButton.vue'
import ErrorState from '@/components/ui/ErrorState.vue'
import EmptyState from '@/components/ui/EmptyState.vue'
import StatusTag from '@/components/ui/StatusTag.vue'
import { COMMON_STATUS_LABELS, labelOf } from '@/utils/labels'
import {
  fetchAssistantConfigs,
  fetchConversationPolicySchema,
  saveAssistantConfig,
} from '@/api/endpoints'
import type {
  AssistantConfigDto,
  ConversationPolicyDto,
  ConversationPolicyFieldDto,
  ConversationPolicySchemaDto,
} from '@/api/types'

const toast = useToastStore()

const props = defineProps<{ version?: number }>()

const schema = ref<ConversationPolicySchemaDto | null>(null)
const configs = ref<AssistantConfigDto[]>([])
const selectedConfigId = ref<number | null>(null)
const form = reactive<Record<string, boolean | number>>({})
const loading = ref(false)
const saving = ref(false)
const error = ref('')

const selectedConfig = computed(
  () => configs.value.find((c) => c.config_id === selectedConfigId.value) ?? null,
)
const groups = computed(() => {
  const map = new Map<string, ConversationPolicyFieldDto[]>()
  for (const field of schema.value?.fields ?? []) {
    const list = map.get(field.group) ?? []
    list.push(field)
    map.set(field.group, list)
  }
  return [...map.entries()].map(([name, fields]) => ({ name, fields }))
})

function boolValue(key: string): boolean {
  return Boolean(form[key])
}
function intValue(key: string): number {
  const value = Number(form[key])
  return Number.isFinite(value) ? value : 0
}
function setBool(key: string, event: Event): void {
  form[key] = (event.target as HTMLInputElement).checked
}
function setInt(key: string, event: Event): void {
  form[key] = Number((event.target as HTMLInputElement).value)
}
function fillPolicy(policy: ConversationPolicyDto): void {
  for (const field of schema.value?.fields ?? []) {
    form[field.key] = policy[field.key] as boolean | number
  }
}
function currentPolicy(): ConversationPolicyDto {
  const out: Record<string, boolean | number> = {}
  for (const field of schema.value?.fields ?? []) {
    out[field.key] = field.type === 'boolean' ? boolValue(field.key) : intValue(field.key)
  }
  return out as unknown as ConversationPolicyDto
}
function tone(status: string): 'ok' | 'warning' | 'neutral' | 'critical' {
  if (status === 'PUBLISHED' || status === 'ACTIVE') return 'ok'
  if (status === 'DISABLED' || status === 'SUPERSEDED') return 'neutral'
  if (status === 'DRAFT' || status === 'READY') return 'warning'
  return 'critical'
}

async function load(): Promise<void> {
  loading.value = true
  error.value = ''
  try {
    const [s, list] = await Promise.all([
      fetchConversationPolicySchema(),
      fetchAssistantConfigs(),
    ])
    schema.value = s
    configs.value = list
    if (selectedConfigId.value == null && list.length) {
      selectedConfigId.value = list[0].config_id
    }
    if (selectedConfig.value) fillPolicy(selectedConfig.value.conversation_policy)
  } catch (e) {
    error.value = e instanceof Error ? e.message : '对话策略加载失败'
  } finally {
    loading.value = false
  }
}

watch(selectedConfigId, () => {
  if (selectedConfig.value) fillPolicy(selectedConfig.value.conversation_policy)
})

async function save(): Promise<void> {
  const config = selectedConfig.value
  if (!config || !schema.value) return
  saving.value = true
  error.value = ''
  try {
    const saved = await saveAssistantConfig({
      name: config.name,
      capability_routes: config.capability_routes,
      knowledge_set_ids: config.knowledge_set_ids,
      asset_scope_id: config.asset_scope_id,
      rule_set_id: config.rule_set_id,
      tool_set_id: config.tool_set_id,
      tool_enabled: config.tool_enabled,
      prompt_template_ref: config.prompt_template_ref,
      conversation_policy: currentPolicy(),
      config_id: config.config_id,
      expected_revision: config.revision,
    })
    toast.success(`策略草稿已保存（修订 ${saved.revision}）；发布后才会影响线上会话`)
    configs.value = configs.value.map((c) =>
      c.config_id === saved.config_id ? saved : c,
    )
    fillPolicy(saved.conversation_policy)
  } catch (e) {
    error.value = e instanceof Error ? e.message : '策略保存失败'
  } finally {
    saving.value = false
  }
}

onMounted(load)
watch(() => props.version, load)
</script>

<template>
  <section class="card">
    <header class="card-head">
      <div>
        <h3 class="card-title">对话策略</h3>
        <p class="hint">
          选择要调整的智能体配置；这里只保存草稿，点「发布」后才会影响线上会话。
          记忆、长期记忆、短期窗口、上下文预算与摘要策略都属于智能体参数。
        </p>
      </div>
      <BaseButton type="primary" :loading="saving" :disabled="!selectedConfig || !schema" @click="save">
        保存策略草稿
      </BaseButton>
    </header>

    <ErrorState v-if="error" :text="error" @retry="load" />
    <p v-else-if="loading" class="caption">加载中</p>
    <template v-else>
      <div v-if="!configs.length" class="empty-box">
        <EmptyState text="尚无智能体配置" />
        <p class="hint">先在上方「新建配置」创建草稿，再回来设置对话策略。</p>
      </div>
      <template v-else>
        <label class="field">
          <span class="label">智能体配置</span>
          <select v-model.number="selectedConfigId">
            <option v-for="c in configs" :key="c.config_id" :value="c.config_id">
              {{ c.name }} · {{ labelOf(COMMON_STATUS_LABELS, c.status) }} · 修订 {{ c.revision }}
            </option>
          </select>
        </label>

        <div v-if="selectedConfig" class="policy-meta">
          <StatusTag
            :tone="tone(selectedConfig.status)"
            :text="labelOf(COMMON_STATUS_LABELS, selectedConfig.status)"
          />
          <span class="caption">当前修订 {{ selectedConfig.revision }}</span>
          <span class="caption">保存使用 CAS，冲突会提示刷新</span>
        </div>

        <div class="policy-groups">
          <fieldset v-for="group in groups" :key="group.name" class="policy-group">
            <legend>{{ group.name }}</legend>
            <label v-for="field in group.fields" :key="field.key" class="policy-field">
              <span class="policy-label">
                {{ field.label }}
                <em class="caption">{{ field.key }}</em>
              </span>
              <span class="policy-control">
                <input
                  v-if="field.type === 'boolean'"
                  type="checkbox"
                  :checked="boolValue(field.key)"
                  @change="setBool(field.key, $event)"
                />
                <input
                  v-else
                  type="number"
                  class="num"
                  :value="intValue(field.key)"
                  :min="field.min"
                  :max="field.max"
                  @input="setInt(field.key, $event)"
                />
                <em class="caption">{{ field.description }}</em>
                <em v-if="field.enforced === false" class="caption warn">
                  声明值：到期清理由运维任务执行
                </em>
              </span>
            </label>
          </fieldset>
        </div>
      </template>
    </template>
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
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 10px;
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
  margin: 5px 0 0;
  max-width: 880px;
}
.caption { color: var(--txt-3); font-size: 12px; }
.caption.warn { color: #b45309; }
.field { display: flex; flex-direction: column; gap: 6px; }
.field .label { font-size: 12px; color: var(--txt-2); }
.field select,
.field input,
.num {
  padding: 0 8px;
  border: 1px solid var(--line);
  border-radius: 6px;
  background: var(--panel-2);
  color: var(--txt);
  font: 12.5px/1.5 var(--font-ui);
}
.field select,
.field input,
.num { height: 32px; }
.num { width: 120px; font-family: var(--font-mono); }
.policy-meta { display: flex; align-items: center; gap: 10px; margin: 8px 0 12px; }
.policy-groups { display: flex; flex-direction: column; gap: 12px; margin-top: 12px; }
.policy-group { border: 1px solid var(--line); border-radius: 8px; padding: 10px 12px 12px; }
.policy-group legend { padding: 0 6px; color: var(--txt-2); font-size: 12px; }
.policy-field {
  display: grid;
  grid-template-columns: 220px 1fr;
  gap: 12px;
  padding: 6px 0;
  align-items: start;
}
.policy-label { display: flex; flex-direction: column; gap: 2px; color: var(--txt); font-size: 13px; }
.policy-control { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.policy-control input[type='checkbox'] { width: 16px; height: 16px; }
.empty-box { padding: 12px 0; }
</style>
