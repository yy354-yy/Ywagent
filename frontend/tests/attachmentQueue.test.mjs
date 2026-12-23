// Node 22.15+: node --test tests/attachmentQueue.test.mjs
import test from 'node:test'
import assert from 'node:assert/strict'
import { registerHooks } from 'node:module'

registerHooks({
  resolve(specifier, context, next) {
    if (specifier === '@/api/client') return next(new URL('../src/api/client.ts', import.meta.url).href, context)
    return next(specifier, context)
  },
})
const { useAttachmentQueue } = await import('../src/composables/attachmentQueue.ts')
const requests = []
globalThis.XMLHttpRequest = class {
  upload = {}
  open() {}
  setRequestHeader() {}
  getResponseHeader() { return null }
  send(form) { this.file = form.get('files'); requests.push(this) }
  abort() { this.aborted = true; this.onabort() }
  async finish(...attachments) {
    this.status = 200
    this.response = { data: { attachments } }
    this.onload()
    await Promise.resolve()
  }
}
const file = name => new File(['test'], name)

test('unsupported, mismatched MIME and empty files never start uploads or retries', async () => {
  const q = useAttachmentQueue()
  const count = requests.length
  q.add([file('report.exe'), new File(['test'], 'report.pdf', { type: 'image/jpeg' }), new File([], 'empty.log')])
  assert.equal(q.items.length, 3)
  assert.ok(q.items.every(i => i.phase === '失败' && i.retryable === false && i.error))
  for (const i of q.items) await q.retry(i)
  assert.equal(requests.length, count)
  assert.ok(q.blocker.value)
  q.clear()
  assert.equal(q.blocker.value, '')
})

test('permission failures do not invite blind retries; independent drafts keep their own attachments', async () => {
  const a = useAttachmentQueue(), b = useAttachmentQueue()
  a.add([file('a.log')])
  b.add([file('b.log')])
  const [first, second] = requests.slice(-2)
  first.status = 403
  first.onload()
  await second.finish(text('b.log'))
  assert.match(a.items[0].error, /权限/)
  assert.equal(a.items[0].retryable, false)
  assert.equal(a.prepared.value.length, 0)
  assert.equal(b.prepared.value[0].name, 'b.log')
  assert.equal(b.blocker.value, '')
})
const text = (name, chars = 4) => ({ name, doc_type: 'MD', chars, text: 'a'.repeat(chars) })
const page = { name: 'scan 1', doc_type: 'IMAGE', chars: 0, text: '', data_url: 'data:image/png;base64,AAAA' }

test('upload completion is not readiness; retry only failed item; preserve order', async () => {
  const q = useAttachmentQueue()
  q.add([file('scan.pdf'), file('test.log')])
  const [first, second] = q.items
  const [scan, log] = requests.slice(-2)
  scan.upload.onprogress({ loaded: 3, total: 4, lengthComputable: true })
  assert.equal(first.percent, 75)
  scan.upload.onload()
  assert.equal(first.phase, '解析中')
  assert.ok(q.blocker.value)
  await log.finish({ error: '损坏' })
  await scan.finish(page, { ...page, name: 'scan 2' })
  assert.equal(second.error, '损坏')
  assert.ok(q.blocker.value)
  const count = requests.length
  void q.retry(first)
  void q.retry(second)
  assert.equal(requests.length, count + 1)
  assert.equal(requests.at(-1).file.name, 'test.log')
  await requests.at(-1).finish(text('test.log'))
  assert.equal(q.blocker.value, '')
  assert.deepEqual(q.prepared.value.map(a => a.file), [first.file, first.file, second.file])
})

test('remove aborts request and ignores late events', async () => {
  const q = useAttachmentQueue()
  q.add([file('data.txt')])
  const xhr = requests.at(-1)
  q.clear()
  assert.equal(xhr.aborted, true)
  xhr.upload.onload()
  await xhr.finish(text('data.txt'))
  assert.equal(q.prepared.value.length, 0)
})

test('aggregate limits include all PDF pages and text', async () => {
  const q = useAttachmentQueue()
  q.add(['a', 'b', 'c'].map(n => file(n + '.txt')))
  for (const req of requests.slice(-3)) await req.finish(text(req.file.name, 96000))
  assert.match(q.blocker.value, /192000/)
  q.remove(q.items[1])
  assert.equal(q.blocker.value, '')
  q.add([file('a.pdf'), file('b.pdf'), file('c.png')])
  for (const req of requests.slice(-3)) await req.finish(...Array(req.file.name.endsWith('png') ? 1 : 6).fill(page))
  assert.match(q.blocker.value, /12 张/)
  q.remove(q.items.at(-1))
  assert.equal(q.blocker.value, '')
})
