<script setup lang="ts">
/* 历史对话（M4-13）：
 * 只展示会话记录与消息，不在这里改任何设置。
 * - 会话列表 / 会话详情 / 生效策略（只读）
 * - 默认对话策略与长期偏好已移到「智能体配置」页（/assistant-config）。
 * - 单会话覆盖已下线：设置统一在智能体配置里按智能体维护。 */
import { computed, onMounted, ref, watch } from 'vue'
import BaseTable, { type TableColumn } from '@/components/ui/BaseTable.vue'
import BaseButton from '@/components/ui/BaseButton.vue'
import BaseDrawer from '@/components/ui/BaseDrawer.vue'
import ErrorState from '@/components/ui/ErrorState.vue'
import EmptyState from '@/components/ui/EmptyState.vue'
import {
  fetchConversation,
  fetchConversationMessages,
  fetchConversationPolicy,
  fetchConversations,
  type AdminRow,
} from '@/api/endpoints'
import type { ConversationPolicyViewDto } from '@/api/types'

const pageTitle = '历史对话'

const rows = ref<AdminRow[]>([])
const total = ref(0)
const page = ref(1)
const pageSize = 20
const loading = ref(false)
const error = ref('')

function message(e: unknown, fallback: string): string {
  return e instanceof Error ? e.message : fallback
}

const columns: TableColumn[] = [
  { key: 'conversationId', title: '会话标识', width: '260px', mono: true },
  { key: 'createdAt', title: '创建时间', width: '190px', mono: true },
  { key: 'lastActiveAt', title: '最近活跃', width: '190px', mono: true },
  { key: 'actions', title: '操作', width: '120px' },
]

const get = (row: AdminRow, ...keys: string[]) =>
  keys.map((k) => row[k]).find((v) => v !== undefined && v !== null)
const idOf = (row: AdminRow) =>
  String(get(row, 'publicId', 'conversationId', 'sessionId', 'id') ?? '')

async function load(): Promise<void> {
  loading.value = true
  error.value = ''
  try {
    const r = await fetchConversations(page.value, pageSize)
    rows.value = r.items
    total.value = r.total
  } catch (e) {
    error.value = message(e, '会话列表加载失败')
  } finally {
    loading.value = false
  }
}
onMounted(load)
watch(page, load)

/* ---------- 会话详情（只读） ---------- */
const detailOpen = ref(false)
const detail = ref<AdminRow | null>(null)
const messages = ref<AdminRow[]>([])
const detailLoading = ref(false)
const detailError = ref('')
const policy = ref<ConversationPolicyViewDto | null>(null)

function content(row: AdminRow): string {
  return String(get(row, 'content', 'text', 'message', 'body') ?? '—')
}
function role(row: AdminRow): string {
  return String(get(row, 'role', 'messageRole', 'senderType') ?? 'MESSAGE')
}

async function inspect(row: AdminRow): Promise<void> {
  const id = idOf(row)
  if (!id) return
  detailOpen.value = true
  detailLoading.value = true
  detail.value = null
  messages.value = []
  policy.value = null
  detailError.value = ''
  try {
    const [d, m, p] = await Promise.all([
      fetchConversation(id),
      fetchConversationMessages(id),
      fetchConversationPolicy(id),
    ])
    detail.value = d
    messages.value = m
    policy.value = p
  } catch (e) {
    detailError.value = message(e, '会话详情加载失败')
  } finally {
    detailLoading.value = false
  }
}

function policySummary(view: ConversationPolicyViewDto | null): string {
  if (!view) return '—'
  const p = view.policy
  return [
    p.memory_enabled ? '记忆开' : '记忆关',
    p.long_term_memory_enabled ? '长期记忆开' : '长期记忆关',
    `短期窗口 ${p.short_term_window} 条`,
    `预算 ${p.context_token_budget} token`,
    p.summary_enabled ? `摘要 ${p.summary_trigger_rounds}/${p.summary_keep_rounds} 轮` : '摘要关',
  ].join(' · ')
}

const policySource = computed(() => {
  if (!policy.value) return '—'
  return policy.value.sources.assistant === 'ACTIVE_RELEASE' ? '助手活动发布' : '内置默认'
})
</script>

<template>
  <div class="conversations">
    <header class="page-head">
      <div>
        <p class="page-kicker">会话 · 运行记录</p>
        <h2 class="page-title">{{ pageTitle }}</h2>
        <p class="hint">
          会话列表来自真实 conversation 服务，仅展示当前用户有权访问的记录。
          对话策略、长期偏好和发布都在「智能体配置」里维护；这里只读展示生效策略。
        </p>
      </div>
      <BaseButton @click="load">刷新</BaseButton>
    </header>

    <!-- 会话列表 -->
    <section class="card">
      <header class="card-head">
        <h3 class="card-title">会话列表</h3>
        <span class="caption">共 {{ total }} 条 · 第 {{ page }} 页</span>
      </header>
      <ErrorState v-if="error && !rows.length" :text="error" @retry="load" />
      <BaseTable v-else :columns="columns" :rows="rows" :loading="loading" row-key="conversationId">
        <template #cell-actions="{ row }">
          <BaseButton @click="inspect(row as AdminRow)">查看</BaseButton>
        </template>
        <template #empty>
          <EmptyState text="当前账号尚无会话记录" />
        </template>
      </BaseTable>
      <footer class="pager">
        <BaseButton :disabled="page <= 1" @click="page -= 1">上一页</BaseButton>
        <BaseButton :disabled="page * pageSize >= total" @click="page += 1">下一页</BaseButton>
      </footer>
    </section>

    <!-- 会话详情 -->
    <BaseDrawer v-model:open="detailOpen" title="会话详情" :width="760">
      <p v-if="detailLoading" class="caption">加载中</p>
      <ErrorState v-else-if="detailError" :text="detailError" />
      <template v-else>
        <div v-if="detail" class="meta">
          <span>会话</span>
          <strong class="mono">{{ idOf(detail) }}</strong>
          <span>消息 {{ messages.length }} 条</span>
        </div>

        <section class="detail-block">
          <header class="block-head">
            <h4>生效策略</h4>
            <span class="caption">
              来源：{{ policySource }}
              <template v-if="policy?.sources.assistant_ref">
                · {{ policy.sources.assistant_ref.name }} v{{ policy.sources.assistant_ref.release_version }}
              </template>
            </span>
          </header>
          <p class="policy-summary mono">{{ policySummary(policy) }}</p>
          <p class="hint">
            如需调整记忆、窗口或摘要等参数，请到「智能体配置」修改对应配置并重新发布。
          </p>
        </section>

        <div class="message-list">
          <article
            v-for="(item, index) in messages"
            :key="String(get(item, 'messageId', 'id') ?? index)"
            :class="['message', role(item).toLowerCase()]"
          >
            <header>
              <strong>{{ role(item) }}</strong>
              <span class="mono">{{ get(item, 'createdAt', 'timestamp') ?? '' }}</span>
            </header>
            <p>{{ content(item) }}</p>
          </article>
          <p v-if="!messages.length" class="empty">该会话暂无消息</p>
        </div>
      </template>
    </BaseDrawer>
  </div>
</template>

<style scoped>
.conversations {
  display: flex;
  flex-direction: column;
  gap: 16px;
  padding: 26px 28px 40px;
  transform-origin: 50% 0;
}
.page-head {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  gap: 14px 24px;
  flex-wrap: wrap;
}
.page-title {
  margin: 0;
  font-size: 26px;
  line-height: 1.15;
  font-weight: 720;
  letter-spacing: -0.03em;
}
.page-kicker { margin-bottom: 6px; color: var(--acc); font: 9.5px/1 var(--font-mono); letter-spacing: 0.18em; text-transform: uppercase; }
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
  margin-bottom: 12px;
}
.card-title {
  margin: 0 0 4px;
  font-size: 14px;
  font-weight: 620;
  letter-spacing: -0.01em;
}
.hint {
  color: var(--txt-3);
  font-size: 12px;
  margin: 0;
  max-width: 920px;
}
.caption {
  color: var(--txt-3);
  font-size: 12px;
}
.meta {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 12px 14px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: var(--panel-2);
  color: var(--txt-3);
  font-size: 12px;
}
.meta strong {
  color: var(--txt);
  font-weight: 400;
}
.detail-block {
  margin-top: 16px;
  padding: 14px;
  border: 1px solid var(--line);
  border-radius: 10px;
}
.block-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 12px;
}
.block-head h4 {
  margin: 0;
  font-size: 14px;
}
.policy-summary {
  margin: 8px 0 10px;
  color: var(--txt-2);
  font-size: 12px;
  line-height: 1.7;
}
.pager {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 12px;
}
.message-list {
  display: flex;
  flex-direction: column;
  gap: 12px;
  margin-top: 16px;
}
.message {
  max-width: 88%;
  padding: 14px 16px;
  border: 1px solid var(--line);
  border-radius: 12px;
  background: var(--panel);
}
.message.user {
  align-self: flex-end;
  background: var(--active);
}
.message header {
  display: flex;
  justify-content: space-between;
  gap: 16px;
  color: var(--txt-3);
  font-size: 11px;
}
.message header strong {
  font-weight: 500;
  color: var(--txt-2);
}
.message p {
  margin-top: 8px;
  white-space: pre-wrap;
  color: var(--txt);
  font-size: 13px;
  line-height: 1.7;
}
.empty {
  padding: 48px;
  text-align: center;
  color: var(--txt-3);
}
.mono {
  font-family: var(--font-mono);
}
</style>
