import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { registerHooks } from 'node:module'
import { createPinia, setActivePinia } from 'pinia'
import { label } from '../src/stores/runTimeline.ts'

async function withSession(fn) {
  const hooks = registerHooks({
    resolve(specifier, context, next) {
      if (specifier === '@/utils/chatFiles') return next('../utils/chatFiles.ts', context)
      return next(specifier === './runTimeline' ? './runTimeline.ts' : specifier, context)
    },
  })
  try {
    setActivePinia(createPinia())
    const { useSessionStore } = await import('../src/stores/session.ts')
    await fn(useSessionStore())
  } finally {
    hooks.deregister()
  }
}

const artifact = (id, name, ext, mime) => ({
  artifact_id: id, name, filename: name, extension: ext, content_type: mime,
  size: 4096, size_bytes: 4096, sha256: 'x', status: 'READY',
  download_url: `/api/v1/agent-artifacts/${id}/download`,
})
const docx = () => artifact('pub-1', '巡检报告.docx', '.docx', 'application/vnd.openxmlformats-officedocument.wordprocessingml.document')

function filesOf(store) {
  return store.messages.flatMap(m => m.parts.filter(p => p.kind === 'files').flatMap(p => p.files))
}
function partKinds(store) {
  return store.messages.flatMap(m => m.parts.map(p => p.kind))
}
function aiTexts(store) {
  return store.messages.flatMap(m => m.parts.filter(p => p.kind === 'ai').map(p => p.text))
}

test('Item69：明确文件请求先流式文字后文件卡片，生成中只用文字与阶段进度体现', async () => {
  await withSession(store => {
    const send = (id, event, data = {}, runId = 'r1') => store.applySseEvent({ id, event, data, runId })
    store.beginRun('r1')
    send(1, 'node.started', { node_id: 'artifact_generate', status: 'RUNNING' })
    assert.equal(filesOf(store).length, 0, 'node.started 不提前创建任何文件占位卡')
    assert.equal(partKinds(store).includes('files'), false)
    let stage = store.runNodes.find(node => node.node_id === 'artifact_generate')
    assert.equal(stage.status, 'RUNNING')
    assert.equal(label(stage), '生成文件', '运行时间线展示生成文件阶段')

    // 后端最终契约：ArtifactGenerateNode 写码前先流式输出 intro，随后才执行生成/发 files.ready。
    const intro = '好的，我将为你生成「巡检报告」，正在准备内容并执行生成，请稍候。\n\n'
    send(2, 'text.delta', { text: intro })
    assert.equal(aiTexts(store).join(''), intro)
    assert.equal(filesOf(store).length, 0, 'intro 文字后仍不创建生成中占位卡')
    assert.equal(partKinds(store).includes('files'), false)
    stage = store.runNodes.find(node => node.node_id === 'artifact_generate')
    assert.equal(stage.status, 'RUNNING', '生成中阶段进度继续保留')

    send(3, 'tool.completed', { tool_name: 'artifact.python_generate', status: 'FAILED' })
    assert.equal(filesOf(store).length, 0)
    assert.ok(store.runNodes.some(node => node.tools?.some(tool => tool.tool_name === 'artifact.python_generate' && tool.status === 'FAILED')))
    send(4, 'text.delta', { text: '正在调整生成方案并重试…' })
    send(5, 'tool.completed', { tool_name: 'artifact.python_generate', status: 'OK' })
    assert.equal(filesOf(store).length, 0, 'files.ready 之前不插真实文件卡片')

    send(6, 'files.ready', { files: [docx()] })
    let files = filesOf(store)
    assert.equal(files.length, 1, 'files.ready 才插入真实卡片')
    assert.equal(files[0].id, 'pub-1')
    assert.equal(files[0].status, 'ready')
    assert.equal(files[0].statusText, '可下载')
    assert.equal(files[0].kind, 'word')
    assert.equal(files[0].downloadable, true)
    assert.ok(partKinds(store).indexOf('ai') < partKinds(store).indexOf('files'), '文字在前、文件卡片在后')

    send(7, 'text.delta', { text: '报告已生成，请点击下方卡片下载。' })
    send(8, 'node.completed', { node_id: 'artifact_generate', status: 'SUCCEEDED' })
    send(9, 'run.completed', { final_message_id: 'm1' })
    assert.equal(store.runStatus, 'completed')
    assert.ok(aiTexts(store).join('').includes(intro))
    assert.ok(aiTexts(store).join('').includes('报告已生成，请点击下方卡片下载。'))
    files = filesOf(store)
    assert.equal(files.length, 1)
    assert.equal(files[0].status, 'ready')
    assert.ok(partKinds(store).indexOf('ai') < partKinds(store).indexOf('files'))
  })
})

test('Item69：files.ready 先于 text.delta 到达时，文字仍排在文件卡片之前且流式更新不丢', async () => {
  await withSession(store => {
    const send = (id, event, data = {}, runId = 'r2') => store.applySseEvent({ id, event, data, runId })
    store.beginRun('r2')
    send(1, 'files.ready', { files: [docx()] })
    assert.equal(filesOf(store).length, 1)
    assert.deepEqual(partKinds(store), ['files'])
    send(2, 'text.delta', { text: '报告已生成，' })
    assert.deepEqual(partKinds(store), ['ai', 'files'], '后到的正文插到文件卡片之前')
    send(3, 'text.delta', { text: '请下载查看。' })
    assert.equal(aiTexts(store).join(''), '报告已生成，请下载查看。')
    assert.equal(filesOf(store).length, 1)
    assert.deepEqual(partKinds(store), ['ai', 'files'])
    send(4, 'run.completed', { final_message_id: 'm2' })
    const ai = store.messages.flatMap(m => m.parts).find(p => p.kind === 'ai')
    assert.equal(ai.streaming, false)
    assert.equal(filesOf(store)[0].status, 'ready')
  })
})

test('Item69：路由误触发/空代码/工具失败优雅降级不出现生成失败死卡片', async () => {
  // 场景 A：非明确文件需求走普通文字回答（后端守卫跳过 artifact 节点），无任何文件卡片。
  await withSession(store => {
    const send = (id, event, data = {}, runId = 'r3') => store.applySseEvent({ id, event, data, runId })
    store.beginRun('r3')
    send(1, 'node.started', { node_id: 'artifact_generate', skipped: true, status: 'SKIPPED' })
    assert.equal(filesOf(store).length, 0, 'skipped 节点不创建生成中占位')
    send(2, 'text.delta', { text: '下面给出一组模拟数据，并用 Markdown 表格和图表说明：' })
    send(3, 'text.delta', { text: '| 指标 | 数值 |\n| --- | --- |\n| QPS | 1200 |' })
    send(4, 'run.completed', { final_message_id: 'm3' })
    assert.equal(filesOf(store).length, 0)
    assert.equal(partKinds(store).includes('files'), false)
    assert.ok(aiTexts(store).join('').includes('Markdown 表格'))
    assert.equal(store.runStatus, 'completed')
  })

  // 场景 B：空代码/轮次耗尽，后端按最终契约不发 file.failed，只流式输出引导+降级正文。
  await withSession(store => {
    const send = (id, event, data = {}, runId = 'r4') => store.applySseEvent({ id, event, data, runId })
    store.beginRun('r4')
    send(1, 'node.started', { node_id: 'artifact_generate', status: 'RUNNING' })
    assert.equal(filesOf(store).length, 0, '前置引导文字前不出现任何占位卡')
    send(2, 'text.delta', { text: '好的，我将为你生成「巡检报告」，正在准备内容并执行生成，请稍候。\n\n' })
    assert.equal(filesOf(store).length, 0, 'intro 后、files.ready 前不插生成中卡片')
    assert.equal(partKinds(store).includes('files'), false)
    send(3, 'tool.completed', { tool_name: 'artifact.python_generate', status: 'FAILED' })
    assert.equal(filesOf(store).length, 0)
    // 最终失败：无 file.failed，Compose 流式降级文字；node.completed/run.completed 不生成失败死卡片。
    const fallback = '这次未能生成可下载文件。请稍后重试，或直接告诉我你希望包含的数据项和格式，我可以先在对话中用文字和表格为你整理。'
    send(4, 'text.delta', { text: fallback })
    send(5, 'node.completed', { node_id: 'artifact_generate', status: 'SUCCEEDED' })
    send(6, 'run.completed', { final_message_id: 'm4' })
    assert.equal(filesOf(store).length, 0)
    assert.equal(partKinds(store).includes('files'), false)
    assert.ok(aiTexts(store).join('').includes(fallback))
    assert.equal(store.runStatus, 'completed')
  })

  // 场景 C：历史失败消息只有正文 + artifact_result（无 artifacts），不出现失败卡片。
  await withSession(store => {
    store.loadHistory('c1', [
      { messageId: 'u1', role: 'user', content: '帮我生成模拟数据图表报告' },
      {
        messageId: 'a1', role: 'assistant', createdAt: '2026-12-24T00:00:00Z',
        content: '好的，我将为你生成「巡检报告」，正在准备内容并执行生成，请稍候。\n\n这次未能生成可下载文件。请稍后重试。',
        artifact_result: { ok: false, rounds: 3, error: '模型未返回可执行代码' },
      },
    ], '降级')
    assert.equal(filesOf(store).length, 0)
    assert.equal(partKinds(store).includes('files'), false)
    assert.ok(aiTexts(store).join('').includes('这次未能生成可下载文件'))
  })

  // 场景 D：后端契约 artifact_result 仅供诊断；即使历史 content 为空，前端也不消费它生成失败死文案/失败卡。
  await withSession(store => {
    store.loadHistory('c2', [
      { messageId: 'u2', role: 'user', content: '生成报告' },
      { messageId: 'a2', role: 'assistant', content: '', artifact_result: { ok: false, error: '文件生成超时' } },
    ], '超时')
    assert.equal(filesOf(store).length, 0)
    assert.equal(partKinds(store).includes('files'), false)
    assert.equal(aiTexts(store).join(''), '', '不渲染 artifact_result 死文案')
    assert.deepEqual(partKinds(store), ['user'])
  })
})

test('Item69：历史回放顺序为正文在前、卡片在后，且终态清理生成中占位', async () => {
  await withSession(store => {
    store.loadHistory('c3', [
      { messageId: 'u1', role: 'user', content: '生成巡检报告' },
      {
        messageId: 'a1', role: 'assistant', content: '已生成巡检报告，请下载：', createdAt: '2026-12-24T00:00:01Z',
        artifacts: [docx()],
      },
    ], '巡检报告')
    assert.deepEqual(partKinds(store), ['user', 'ai', 'files'])
    assert.equal(filesOf(store).length, 1)
    assert.equal(filesOf(store)[0].status, 'ready')
  })

  await withSession(store => {
    const send = (id, event, data = {}, runId = 'r5') => store.applySseEvent({ id, event, data, runId })
    store.sendUser('生成报告')
    store.beginRun('r5')
    send(1, 'node.started', { node_id: 'artifact_generate', status: 'RUNNING' })
    assert.equal(filesOf(store).length, 0)
    send(2, 'text.delta', { text: '好的，我将为你生成「巡检报告」，正在准备内容并执行生成，请稍候。\n\n' })
    assert.equal(filesOf(store).length, 0, '未到 files.ready 不显示任何文件卡片')
    send(3, 'run.canceled', { reason: 'USER' })
    assert.equal(filesOf(store).length, 0, '取消后不生成失败卡')
    assert.equal(partKinds(store).includes('files'), false)
    assert.ok(store.runNodes.find(node => node.node_id === 'artifact_generate')?.status !== 'RUNNING')
  })
})

test('Item69：组件静态守卫（失败卡隐藏、正文与卡片顺序、进度文案/无障碍）', () => {
  const read = rel => readFileSync(new URL(rel, import.meta.url), 'utf8')
  const stream = read('../src/components/chat/MessageStream.vue')
  assert.ok(stream.includes('function visibleFiles'))
  assert.ok(stream.includes("file.status !== 'failed'"))
  assert.ok(stream.includes('visibleFiles(part.files).length'))
  assert.ok(stream.indexOf('<AiText') < stream.indexOf('class="file-cards"'), '模板中正文排在文件卡片前')
  const card = read('../src/components/chat/ChatFileCard.vue')
  for (const token of ['file.name', 'file.statusText', 'file.generating', 'role="status"', 'prefers-reduced-motion']) {
    assert.ok(card.includes(token), `ChatFileCard.vue 缺少 ${token}`)
  }
  const session = read('../src/stores/session.ts')
  for (const token of ['clearRunGeneratingFiles', 'ensureAiPart', "file.status !== 'failed'"]) {
    assert.ok(session.includes(token), `session.ts 缺少 ${token}`)
  }
  // Item69 最终契约：不提前建生成中占位卡，失败不转 failed 死卡，不消费 artifact_result 死文案。
  for (const forbidden of ['artifact-generating', '文件生成中', 'artifactProgress', 'settleRunFiles', 'settleGeneratingChatFiles', 'artifact_result', '文件生成失败']) {
    assert.equal(session.includes(forbidden), false, `session.ts 不应包含 ${forbidden}`)
  }
  const timeline = read('../src/stores/runTimeline.ts')
  assert.ok(timeline.includes("artifact_generate: '生成文件'"))
  const timelineView = read('../src/components/chat/RunTimeline.vue')
  assert.ok(timelineView.includes("current?.node_id === 'artifact_generate'"))
  assert.ok(timelineView.includes('label(current)'))
})
