<script setup lang="ts">
/* 历史会话（管理中心 · 留存日志）：
 * 面向审计的跨用户会话留存，只读展示，不提供修改/删除。
 * - 列表：会话标识 / 用户 / 消息数 / 创建时间 / 最近活跃，支持关键词筛选
 * - 详情：会话归属、生效策略、消息顺序记录
 * 权限码 audit:read；普通用户的个人会话入口只保留「新建对话」。 */
import { computed, onMounted, reactive, ref } from 'vue'
import BaseTable, { type TableColumn } from '@/components/ui/BaseTable.vue'
import BaseButton from '@/components/ui/BaseButton.vue'
import BaseDrawer from '@/components/ui/BaseDrawer.vue'
import BaseInput from '@/components/ui/BaseInput.vue'
import ErrorState from '@/components/ui/ErrorState.vue'
import EmptyState from '@/components/ui/EmptyState.vue'
import {
  fetchAuditConversation,
  fetchAuditConversationMessages,
  fetchAuditConversations,
  type AdminRow,
} from '@/api/endpoints'
import type { ConversationPolicyViewDto } from '@/api/types'

const rows = ref<AdminRow[]>([])
const total = ref(0)
const page = ref(1)
const pageSize = 20
const loading = ref(false)
const error = ref('')
const filters = reactive({ keyword: '' })

function message(e: unknown, fallback: string): string {
  return e instanceof Error ? e.message : fallback
}
const fmt = (value: unknown) =>
  typeof value === 'string' && value ? value.replace('T', ' ').slice(0, 19) : '—'

const columns: TableColumn[] = [
  { key: 'conversationId', title: '会话标识', width: '250px', mono: true },
  { key: 'user', title: '用户', width: '200px' },
  { key: 'messageCount', title: '消息数', width: '90px', align: 'right', mono: true },
  { key: 'createdAt', title: '创建时间', width: '175px', mono: true },
  { key: 'lastActiveAt', title: '最近活跃', width: '175px', mono: true },
  { key: 'actions', title: '操作', width: '90px' },
]

const get = (row: AdminRow, ...keys: string[]) =>
  keys.map((k) => row[k]).find((v) => v !== undefined && v !== null)
const idOf = (row: AdminRow) =>
  String(get(row, 'conversationId', 'conversation_id', 'publicId', 'sessionId', 'id') ?? '')
const userName = (row: AdminRow) =>
  String(get(row, 'displayName', 'display_name', 'username') ?? '—')
const userAccount = (row: AdminRow) => String(row.username ?? '')
const stamp = (row: AdminRow | null, camel: string, snake: string) =>
  fmt(get(row ?? {}, camel, snake))

const pages = computed(() => Math.max(1, Math.ceil(total.value / pageSize)))

async function load(): Promise<void> {
  loading.value = true
  error.value = ''
  try {
    const r = await fetchAuditConversations({
      page: page.value,
      pageSize,
      keyword: filters.keyword.trim() || undefined,
    })
    rows.value = r.items
    total.value = r.total
  } catch (e) {
    error.value = message(e, '会话留存加载失败')
  } finally {
    loading.value = false
  }
}
onMounted(load)

function search(): void {
  page.value = 1
  void load()
}
function reset(): void {
  filters.keyword = ''
  search()
}
function goto(next: number): void {
  page.value = Math.min(Math.max(1, next), pages.value)
  void load()
}

/* ---------- 会话详情（只读） ---------- */
const detailOpen = ref(false)
const detailRow = ref<AdminRow | null>(null)
const detailConversation = ref<AdminRow | null>(null)
const messages = ref<AdminRow[]>([])
const detailLoading = ref(false)
const detailError = ref('')
const policy = ref<ConversationPolicyViewDto | null>(null)

function content(row: AdminRow): string {
  return String(get(row, 'content', 'text', 'message', 'body') ?? '—')
}
function role(row: AdminRow): string {
  const value = String(get(row, 'role', 'messageRole', 'senderType') ?? '')
  return value === 'user' ? '用户' : value === 'assistant' ? '助手' : value
}

async function inspect(row: AdminRow): Promise<void> {
  const id = idOf(row)
  if (!id) return
  detailOpen.value = true
  detailLoading.value = true
  detailRow.value = row
  detailConversation.value = null
  messages.value = []
  policy.value = null
  detailError.value = ''
  try {
    const [d, m] = await Promise.all([
      fetchAuditConversation(id),
      fetchAuditConversationMessages(id),
    ])
    detailConversation.value = d.conversation
    policy.value = d.policy
    messages.value = [...m].reverse()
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
    `留存 ${p.retention_days} 天`,
  ].join(' · ')
}

const policySource = computed(() => {
  if (!policy.value) return '—'
  return policy.value.sources.assistant === 'ACTIVE_RELEASE' ? '助手活动发布' : '内置默认'
})
</script>

<template>
  <div class="page">
    <header class="page-head">
      <div>
        <p class="page-kicker">系统配置 · 审计留存</p>
        <h1 class="page-title">历史会话</h1>
        <p class="page-desc">
          跨用户的会话留存日志，仅审计只读查看；不会修改或删除任何会话。
          普通用户自己的工作会话在「新建对话」中继续，这里用于追溯其他用户的对话记录。
        </p>
      </div>
      <div class="head-actions">
        <span class="total">共 {{ total }} 条</span>
        <BaseButton @click="load">刷新</BaseButton>
      </div>
    </header>

    <section class="filters">
      <BaseInput
        v-model="filters.keyword"
        label="关键词"
        placeholder="会话标识 / 用户名 / 显示名"
        @keyup.enter="search"
      />
      <div class="actions">
        <BaseButton type="primary" @click="search">查询</BaseButton>
        <BaseButton @click="reset">重置</BaseButton>
      </div>
    </section>

    <ErrorState v-if="error" :text="error" @retry="load" />
    <BaseTable v-else :columns="columns" :rows="rows" :loading="loading" row-key="conversationId">
      <template #cell-conversationId="{ value }"><span class="mono">{{ value ?? '—' }}</span></template>
      <template #cell-user="{ row }">
        <span class="user-cell">
          <span class="nm">{{ userName(row as AdminRow) }}</span>
          <span v-if="userAccount(row as AdminRow)" class="acc mono">@{{ userAccount(row as AdminRow) }}</span>
        </span>
      </template>
      <template #cell-messageCount="{ value }"><span class="mono">{{ value ?? 0 }}</span></template>
      <template #cell-createdAt="{ value }"><span class="mono">{{ fmt(value) }}</span></template>
      <template #cell-lastActiveAt="{ value }"><span class="mono">{{ fmt(value) }}</span></template>
      <template #cell-actions="{ row }">
        <BaseButton @click.stop="inspect(row as AdminRow)">查看</BaseButton>
      </template>
      <template #empty>
        <EmptyState text="所选条件下暂无会话留存" />
      </template>
    </BaseTable>

    <div v-if="pages > 1" class="pager">
      <BaseButton :disabled="page <= 1" @click="goto(page - 1)">上一页</BaseButton>
      <span>{{ page }} / {{ pages }}</span>
      <BaseButton :disabled="page >= pages" @click="goto(page + 1)">下一页</BaseButton>
    </div>

    <BaseDrawer v-model:open="detailOpen" title="会话留存详情" :width="780">
      <p v-if="detailLoading" class="caption">加载中…</p>
      <ErrorState v-else-if="detailError" :text="detailError" />
      <template v-else>
        <dl v-if="detailConversation || detailRow" class="meta">
          <dt>会话</dt>
          <dd class="mono">{{ idOf((detailConversation ?? detailRow) as AdminRow) }}</dd>
          <dt>用户</dt>
          <dd>
            {{ userName((detailConversation ?? detailRow) as AdminRow) }}
            <span v-if="userAccount((detailConversation ?? detailRow) as AdminRow)" class="acc mono">
              @{{ userAccount((detailConversation ?? detailRow) as AdminRow) }}
            </span>
          </dd>
          <dt>消息数</dt>
          <dd class="mono">{{ messages.length }}</dd>
          <dt>创建时间</dt>
          <dd class="mono">{{ stamp((detailConversation ?? detailRow) as AdminRow | null, 'createdAt', 'created_at') }}</dd>
          <dt>最近活跃</dt>
          <dd class="mono">{{ stamp((detailConversation ?? detailRow) as AdminRow | null, 'lastActiveAt', 'last_active_at') }}</dd>
        </dl>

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
          <p class="hint">策略只读展示；调整请到「智能体配置」修改对应智能体后重新发布。</p>
        </section>

        <div class="message-list">
          <article
            v-for="(item, index) in messages"
            :key="String(get(item, 'messageId', 'id') ?? index)"
            :class="['message', role(item) === '用户' ? 'user' : 'assistant']"
          >
            <header>
              <strong>{{ role(item) }}</strong>
              <span class="mono">{{ fmt(get(item, 'createdAt', 'created_at', 'timestamp')) }}</span>
            </header>
            <p>{{ content(item) }}</p>
          </article>
          <p v-if="!messages.length" class="empty">该会话暂无留存消息</p>
        </div>
      </template>
      <template #footer>
        <BaseButton @click="detailOpen = false">关闭</BaseButton>
      </template>
    </BaseDrawer>
  </div>
</template>

<style scoped>
.page {
  display: flex;
  flex-direction: column;
  gap: 14px;
  width: 100%;
}
.page-head {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  gap: 14px 24px;
  flex-wrap: wrap;
}
.page-kicker { margin-bottom: 6px; color: var(--acc); font: 9.5px/1 var(--font-mono); letter-spacing: 0.18em; text-transform: uppercase; }
.head-actions { display: flex; align-items: center; gap: 10px; justify-content: flex-end; }
.total { color: var(--txt-3); font: 11px var(--font-mono); }
.page-desc { margin: 8px 0 0; max-width: 880px; color: var(--txt-3); font-size: 12px; line-height: 1.7; }
.filters {
  display: flex;
  align-items: flex-end;
  gap: 10px;
  flex-wrap: wrap;
  padding: 10px 12px;
  border-radius: 13px;
  border: 1px solid var(--glass-line-soft);
  background: rgba(255, 255, 255, 0.024);
  box-shadow: var(--edge);
}
.filters :deep(.ui-field) { width: 280px; }
.actions { display: flex; gap: 8px; }
.mono { font-family: var(--font-mono); font-size: 11px; color: var(--txt-2); }
.user-cell { display: inline-flex; flex-direction: column; gap: 2px; }
.user-cell .nm { color: var(--txt); }
.user-cell .acc { color: var(--txt-3); font-size: 10.5px; }
.pager { display: flex; align-items: center; justify-content: center; gap: 14px; margin-top: 2px; color: var(--txt-2); font-size: 11.5px; }
.caption { color: var(--txt-3); font-size: 12px; }
.meta {
  display: grid;
  grid-template-columns: 70px minmax(0, 1fr);
  gap: 10px 14px;
  margin: 0;
  padding: 12px 14px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: var(--panel-2);
  font-size: 12px;
}
.meta dt { color: var(--txt-3); }
.meta dd { margin: 0; color: var(--txt); overflow-wrap: anywhere; }
.meta .acc { margin-left: 6px; color: var(--txt-3); font-size: 10.5px; }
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
  flex-wrap: wrap;
}
.block-head h4 { margin: 0; font-size: 14px; }
.policy-summary { margin: 8px 0 10px; color: var(--txt-2); font-size: 12px; line-height: 1.7; }
.hint { color: var(--txt-3); font-size: 12px; margin: 0; }
.message-list { display: flex; flex-direction: column; gap: 12px; margin-top: 16px; }
.message {
  max-width: 88%;
  padding: 14px 16px;
  border: 1px solid var(--line);
  border-radius: 12px;
  background: var(--panel);
}
.message.user { align-self: flex-end; background: var(--active); }
.message header { display: flex; justify-content: space-between; gap: 16px; color: var(--txt-3); font-size: 11px; }
.message header strong { font-weight: 500; color: var(--txt-2); }
.message p { margin-top: 8px; white-space: pre-wrap; color: var(--txt); font-size: 13px; line-height: 1.7; }
.empty { padding: 48px; text-align: center; color: var(--txt-3); }
</style>
