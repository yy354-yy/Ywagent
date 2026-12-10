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
        <p class="hint">保存后需发布才能影响线上会话。</p>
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
        </div>

        <div class="policy-groups">
          <fieldset v-for="group in groups" :key="group.name" class="policy-group">
            <legend>{{ group.name }}</legend>
            <label v-for="field in group.fields" :key="field.key" class="policy-field">
              <span class="policy-label">
                {{ field.label }}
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
                  到期清理由后台执行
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
  border: 1px solid var(--line);
  border-radius: 10px;
  padding: 12px 14px;
  background: rgba(14, 19, 23, 0.5);
  background-clip: padding-box;
}
.card-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 6px;
}
.card-title {
  margin: 0 0 2px;
  font-size: 13px;
  font-weight: 620;
  letter-spacing: -0.01em;
}
.hint {
  color: var(--txt-3);
  font-size: 11px;
  line-height: 1.5;
  margin: 3px 0 0;
  max-width: 820px;
}
.caption { color: var(--txt-3); font-size: 11px; line-height: 1.45; }
.caption.warn { color: #b45309; }
.field { display: flex; flex-direction: column; gap: 4px; }
.field .label { font-size: 11.5px; color: var(--txt-2); }
.field select,
.field input,
.num {
  padding: 0 7px;
  border: 1px solid var(--line);
  border-radius: 5px;
  background: var(--panel-2);
  color: var(--txt);
  font: 12px/1.4 var(--font-ui);
}
.field select,
.field input,
.num { height: 28px; }
.num { width: 88px; font-family: var(--font-mono); }
.policy-meta { display: flex; align-items: center; gap: 8px; margin: 6px 0 8px; }
.policy-groups {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(320px, 1fr));
  gap: 8px 12px;
  margin-top: 8px;
  align-items: start;
}
.policy-group { border: 1px solid var(--line); border-radius: 6px; padding: 4px 10px 6px; }
.policy-group legend { padding: 0 4px; color: var(--txt-2); font-size: 11px; }
.policy-field {
  display: grid;
  grid-template-columns: 160px minmax(0, 1fr);
  gap: 8px;
  padding: 3px 0;
  align-items: center;
}
.policy-label { color: var(--txt); font-size: 12px; line-height: 1.35; }
.policy-control { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; min-width: 0; }
.policy-control input[type='checkbox'] { width: 14px; height: 14px; }
.empty-box { padding: 8px 0; }
</style>
