import { computed, ref, shallowReactive } from 'vue'
import { requestForm } from '@/api/client'
import type { useSessionStore } from '@/stores/session'

export type HistoryFile = {
  id: string; name: string; text: string; index: number; url?: string
}
export type SavedFile = { name: string; size: number; index: number }
function attachmentUrl(session: string, message: string) {
  return `/api/v1/conversations/${encodeURIComponent(session)}/messages/${encodeURIComponent(message)}/attachments`
}

// The runtime issues the durable message ID only after accepting the question.
// Persist the original File objects (not rendered scan pages) independently of the SSE stream.
export function useConversationFiles(session: ReturnType<typeof useSessionStore>) {
  const history = computed(() => session.messages.flatMap(row => (row.historyFiles ?? []).map((item,index): HistoryFile => ({
    id: `history-${row.id}-${index}`, index, ...item,
    url: session.sessionId && row.serverId ? attachmentUrl(session.sessionId, row.serverId) : undefined,
  }))))
  const failures = shallowReactive(new Map<string, () => void>())
  const saving = ref(0)
  let epoch = 0
  function reset() { epoch++; failures.clear(); saving.value = 0 }
  async function archive(conversationId: string, messageId: string, files: File[]) {
    const version = epoch
    failures.delete(messageId)
    saving.value++
    try {
      if (!messageId) throw new Error('missing message id')
      const form = new FormData()
      files.forEach(file => form.append('files', file))
      await requestForm(attachmentUrl(conversationId, messageId), form)
    } catch {
      if (version === epoch) failures.set(messageId, () => void archive(conversationId, messageId, files))
    } finally {
      if (version === epoch) saving.value--
    }
  }
  function retry() { for (const run of [...failures.values()]) run() }
  return { history, archive, failures, saving, retry, reset }
}
