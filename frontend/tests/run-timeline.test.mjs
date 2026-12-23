import { test } from 'node:test'
import assert from 'node:assert/strict'
import { registerHooks } from 'node:module'
import { createPinia, setActivePinia } from 'pinia'

test('run isolation, parallel channels, reconnect replay, fold, failure and revocation', async () => {
  // Node 22.15+: mirror bundler extension resolution without launching a dev server.
  const hooks = registerHooks({
    resolve(specifier, context, next) {
      if (specifier === '@/utils/chatFiles') return next('../utils/chatFiles.ts', context)
      return next(specifier === './runTimeline' ? './runTimeline.ts' : specifier, context)
    },
  })
  try {
    setActivePinia(createPinia())
    const { useSessionStore } = await import('../src/stores/session.ts')
    const store = useSessionStore()
    const send = (id, event, data = {}, runId = 'a') => store.applySseEvent({ id, event, data, runId })
    store.beginRun('a')
    const run = store.messages.at(-1).timeline
    assert.equal(run.stages.length, 0)
    send(1, 'node.started', { node_id: 'decision' })
    send(2, 'node.completed', { node_id: 'decision', status: 'SUCCEEDED', duration_ms: 123 })
    send(3, 'run.started', { capability: 'AUTO', resolved_capability: 'QA' })
    assert.equal(run.task, '知识问答')
    send(4, 'node.started', { node_id: 'retrieve' })
    const channel = (id, channel, status) => send(id, 'retrieval.progress', { channel, channel_id: channel, status })
    channel(5, 'vector', 'RUNNING')
    channel(6, 'keyword', 'RUNNING')
    channel(7, 'graph', 'RUNNING')
    channel(8, 'keyword', 'SUCCEEDED')
    assert.deepEqual(run.stages[1].channels.map(c => c.status), ['RUNNING', 'SUCCEEDED', 'RUNNING'])
    send(9, 'citations.ready', { citations: [] })
    send(10, 'reasoning.delta', { text: 'x' })
    assert.equal(run.expanded, true)
    assert.equal(store.messages.at(-1).parts[0].reasoning, undefined)
    send(11, 'text.delta', { text: 'A' })
    assert.equal(run.expanded, false)
    run.expanded = true
    send(11, 'text.delta', { text: 'A' })
    send(100, 'run.failed', {}, 'previous')
    send(12, 'text.delta', { text: 'B' })
    assert.equal(run.expanded, true)
    assert.equal(store.messages.at(-1).parts[0].text, 'AB')
    run.expanded = false
    send(13, 'run.failed')
    assert.equal(run.expanded, true)
    assert.equal(run.stages[1].status, 'FAILED')
    send(14, 'run.completed')
    assert.equal(store.runStatus, 'failed')
    store.beginRun('b')
    send(15, 'run.completed')
    assert.equal(store.lastSequence, 0)
    send(1, 'run.canceled', { reason: 'PERMISSION_REVOKED' }, 'b')
    assert.equal(store.messages.length, 2)
    store.reset()
    send(16, 'text.delta', { text: 'late' })
    assert.equal(store.messages.length, 0)
    store.beginRun('a')
    const custom = store.messages.at(-1).timeline
    custom.manual = custom.expanded = true
    send(1, 'node.started', {node_id:'compose'})
    send(2, 'tool.completed', {tool_name:'knowledge.search', status:'FAILED', summary:'private'})
    send(3, 'text.delta', {text:'内容'})
    send(4, 'node.completed', {node_id:'compose', status:'SUCCEEDED'})
    send(5, 'run.completed', {duration_ms:684})
    assert.equal(custom.duration,684)
    assert.equal(custom.expanded,true)
    assert.equal(custom.stages[0].tools[0].summary,'')
    assert.equal(custom.stages[0].tools[0].status,'FAILED')
    store.loadHistory('history', [
      { role: 'user', content: '<user_attachments>\r\n【附件：截图.png】（图片）\r\n【附件：服务.log】\r\nbody\r\n</user_attachments>' },
      { role: 'assistant', content: '结果', citations: [{ doc_id: 'D1', chunk_seq: 3 }] },
    ])
    assert.deepEqual(store.messages[0].parts[0].attachments, ['截图.png', '服务.log'])
    assert.equal(store.messages[0].parts[0].text, '')
    assert.equal(store.messages[1].parts[0].citations[0].chunk_seq, 3)
    assert.equal(store.messages[0].historyFiles[1].text,'body')
    assert.equal(store.messages[0].historyFiles[0].text,'')
    store.loadHistory('scan',[{role:'user',messageId:'m1',content:'问题\n<user_attachments>\n【附件：旧.pdf 第1页】（图片）\n\n【附件：旧.pdf 第2页】（图片）\n\n【附件：旧.pdf（说明）】\n页数说明\n\n【附件：a.txt】\nabc\n</user_attachments>'}])
    assert.equal(store.messages[0].serverId,'m1')
    assert.deepEqual(store.messages[0].historyFiles,[{name:'旧.pdf',text:''},{name:'a.txt',text:'abc'}])
  } finally {
    hooks.deregister()
  }
})
