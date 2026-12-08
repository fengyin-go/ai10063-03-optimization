/**
 * 真实 HTTP 集成测试：加载器对接运行中的后端，验证端到端请求瀑布。
 * 需要后端地址：RULE_API_BASE=http://127.0.0.1:8011 node --test tests/*.integration.test.ts
 * 未配置地址时自动跳过。
 */
import assert from 'node:assert/strict'
import { test } from 'node:test'

import { ResumableRuleListLoader, type PageFetcher } from '../src/api/rule-list-loader.ts'

const BASE = process.env.RULE_API_BASE
const enabled = Boolean(BASE)

async function httpJson(path: string, init?: RequestInit) {
  const response = await fetch(`${BASE}${path}`, {
    headers: { 'Content-Type': 'application/json' },
    ...init,
  })
  const body = (await response.json()) as Record<string, unknown>
  return { status: response.status, body }
}

const realFetcher: PageFetcher = async (page, size, revision) => {
  const query = new URLSearchParams({ page: String(page), size: String(size) })
  if (revision !== null) query.set('revision', String(revision))
  const { status, body } = await httpJson(`/api/rule_dict?${query.toString()}`)
  if (status === 503) throw new Error('接口返回 503，服务暂不可用')
  if (status === 409) {
    const detail = body.detail as { code?: string; current_revision?: number; change_note?: string }
    throw Object.assign(new Error(detail?.message ?? '版本冲突'), {
      conflict: {
        kind: detail?.code === 'REVISION_MISSING' ? 'REVISION_MISSING' : 'REVISION_STALE',
        heldRevision: revision,
        currentRevision: detail?.current_revision,
        changeNote: detail?.change_note ?? '',
      },
    })
  }
  return body as Awaited<ReturnType<PageFetcher>>
}

test('真实后端：第二页首次 503 后断点续做，第 1 页不重复且 401 条完整', { skip: !enabled }, async () => {
  await httpJson('/api/test-scenario/reset', { method: 'POST', body: '{}' })
  const { body: armed } = await httpJson('/api/test-scenario/fail-page-once', {
    method: 'POST',
    body: JSON.stringify({ module: 'rule_dict', page: 2 }),
  })
  assert.equal((armed as { ok: boolean }).ok, true)

  const seen: string[] = []
  const countingFetcher: PageFetcher = async (page, size, revision) => {
    seen.push(`page=${page}`)
    return realFetcher(page, size, revision)
  }

  const loader = new ResumableRuleListLoader(countingFetcher, 200)
  await loader.start()
  assert.equal(loader.getState().items.length, 200)

  const firstResume = loader.resume()
  await new Promise((resolve) => {
    const off = loader.subscribe((state) => {
      if (state.status === 'failed') {
        off()
        resolve(null)
      }
    })
  })
  await firstResume
  assert.equal(loader.getState().status, 'failed')
  assert.equal(loader.getState().items.length, 200, '失败保留第一页')

  await loader.resume()
  assert.equal(loader.getState().nextPage, 3)
  await loader.resume()

  const state = loader.getState()
  assert.equal(state.status, 'complete')
  const ids = state.items.map((item) => Number(item.id))
  assert.equal(ids.length, 401)
  assert.equal(new Set(ids).size, 401)
  assert.deepEqual([...ids].sort((a, b) => a - b), Array.from({ length: 401 }, (_, i) => i + 1))
  assert.deepEqual(seen, ['page=1', 'page=2', 'page=2', 'page=3'])
})

test('真实后端：断连期间换版后，旧版续读与新版重载各自自洽', { skip: !enabled }, async () => {
  await httpJson('/api/test-scenario/reset', { method: 'POST', body: '{}' })
  const loader = new ResumableRuleListLoader(realFetcher, 200)
  await loader.start()
  const heldRevision = loader.getState().revision as number

  const { status, body } = await httpJson('/api/test-scenario/mutate-rules', {
    method: 'POST',
    body: JSON.stringify({ move_rule_id: 201, duplicate_name_of: 201 }),
  })
  assert.equal(status, 200)
  const mutation = body as { revision: number; duplicate_rule_id: number; duplicate_name: string }
  assert.equal(mutation.revision, heldRevision + 1)

  // 继续旧版：三页拉全仍是 401 条
  await loader.resume()
  await loader.resume()
  const oldView = loader.getState()
  assert.equal(oldView.status, 'complete')
  assert.equal(oldView.revision, heldRevision)
  assert.equal(oldView.items.length, 401)
  assert.equal(new Set(oldView.items.map((i) => String(i.id))).size, 401)

  // 重载新版：402 条且含同名两条
  await loader.reloadLatest()
  await loader.resume()
  await loader.resume()
  const newView = loader.getState()
  assert.equal(newView.status, 'complete')
  assert.equal(newView.revision, mutation.revision)
  assert.equal(newView.items.length, 402)
  const sameName = newView.items.filter((item) => item.规则名称 === mutation.duplicate_name)
  assert.deepEqual(new Set(sameName.map((item) => Number(item.id))), new Set([201, mutation.duplicate_rule_id]))

  // 按中断前编号 + 旧版本复核，不落到同名新增规则
  const { body: oldRule } = await httpJson(`/api/rule_dict/201?revision=${heldRevision}`)
  const { body: dupRule } = await httpJson(`/api/rule_dict/${mutation.duplicate_rule_id}`)
  assert.equal((oldRule as { id: number }).id, 201)
  assert.notEqual(
    (oldRule as { 附注: string }).附注,
    (dupRule as { 附注: string }).附注,
  )
})
