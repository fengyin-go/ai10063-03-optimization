/**
 * 可恢复加载器单元测试：用内存假 fetcher 复现第二页首次失败与版本漂移，
 * 断言真实请求瀑布（第 1 页不重复传输）与清单自洽性。
 */
import assert from 'node:assert/strict'
import { test } from 'node:test'

import {
  ResumableRuleListLoader,
  type LoaderState,
  type PageFetcher,
  type RulePagePayload,
} from '../src/api/rule-list-loader.ts'

type ServerRule = Record<string, unknown> & { id: number }

function makeRules(count: number, revision: number, prefix = 'R'): ServerRule[] {
  return Array.from({ length: count }, (_, index) => ({
    id: index + 1,
    规则名称: `${prefix}-${index + 1}`,
    revision,
  }))
}

class MockServer {
  revision: number
  currentRevision: number
  rulesByRevision = new Map<number, ServerRule[]>()
  waterfall: string[] = []
  failPage: { page: number; remaining: number } | null = null
  size = 200

  constructor(rules: ServerRule[], revision = 1) {
    this.revision = revision
    this.currentRevision = revision
    this.rulesByRevision.set(revision, rules)
  }

  bump(rules: ServerRule[]) {
    this.currentRevision += 1
    this.revision = this.currentRevision
    this.rulesByRevision.set(this.currentRevision, rules)
  }

  armFailure(page: number) {
    this.failPage = { page, remaining: 1 }
  }

  fetcher: PageFetcher = async (page, size, revision) => {
    const wanted = revision ?? this.currentRevision
    this.waterfall.push(`page=${page} rev=${wanted}`)
    if (this.failPage && this.failPage.page === page && this.failPage.remaining > 0) {
      this.failPage.remaining -= 1
      throw new Error('接口返回 503，服务暂不可用')
    }
    const rules = this.rulesByRevision.get(wanted)
    if (!rules) {
      throw Object.assign(new Error('版本已不在保留范围'), {
        conflict: {
          kind: 'REVISION_MISSING',
          heldRevision: wanted,
          currentRevision: this.currentRevision,
          changeNote: '旧版本已清理',
        },
      })
    }
    const start = (page - 1) * size
    const items = rules.slice(start, start + size)
    return {
      items,
      total: rules.length,
      page,
      size,
      revision: wanted,
      current_revision: this.currentRevision,
      stale: wanted !== this.currentRevision,
      change_note: wanted === this.currentRevision ? '当前集合' : '集合已变化',
    } satisfies RulePagePayload
  }
}

function awaitState(loader: ResumableRuleListLoader, status: string): Promise<LoaderState> {
  return new Promise((resolve) => {
    let unsubscribe: () => void = () => {}
    unsubscribe = loader.subscribe((state) => {
      if (state.status === status) {
        unsubscribe()
        resolve(state)
      }
    })
  })
}

test('第二页首次失败：已读记录保留，恢复只续传后续页，第 1 页不重复', async () => {
  const server = new MockServer(makeRules(401, 1))
  server.armFailure(2)
  const loader = new ResumableRuleListLoader(server.fetcher, 200)

  await loader.start()
  let state = loader.getState()
  assert.equal(state.items.length, 200)
  assert.equal(state.nextPage, 2)
  assert.equal(state.revision, 1)

  // 第一次续传第二页失败
  const failedPromise = awaitState(loader, 'failed')
  await loader.resume()
  const failed = await failedPromise
  assert.equal(failed.status, 'failed')
  assert.equal(failed.items.length, 200, '失败时第一页的 200 条必须保留')
  assert.equal(failed.nextPage, 2, '失败页不推进，恢复仍从第二页开始')
  assert.ok(failed.errorMessage.includes('503'))

  // 恢复后第二页成功，再续第三页直到 complete
  await loader.resume()
  assert.equal(loader.getState().nextPage, 3)
  await loader.resume()
  state = loader.getState()
  assert.equal(state.status, 'complete')
  assert.equal(state.items.length, 401)

  const ids = state.items.map((item) => Number(item.id))
  assert.equal(new Set(ids).size, 401, '编号无重复')
  assert.deepEqual([...ids].sort((a, b) => a - b), Array.from({ length: 401 }, (_, i) => i + 1), '编号无缺失')

  // 真实请求瀑布：page1 一次，page2 两次（先败后成），page3 一次
  assert.deepEqual(server.waterfall, [
    'page=1 rev=1',
    'page=2 rev=1',
    'page=2 rev=1',
    'page=3 rev=1',
  ])
  assert.equal(server.waterfall.filter((step) => step.startsWith('page=1')).length, 1)
})

test('多次中断恢复始终从有效进度继续，不回退页码', async () => {
  const server = new MockServer(makeRules(401, 1))
  const loader = new ResumableRuleListLoader(server.fetcher, 200)

  await loader.start()
  await loader.resume() // 第二页
  assert.equal(loader.getState().nextPage, 3)
  await loader.resume() // 第三页
  assert.equal(loader.getState().status, 'complete')
  assert.deepEqual(server.waterfall, ['page=1 rev=1', 'page=2 rev=1', 'page=3 rev=1'])
})

test('断连期间集合变化：续读遇版本漂移进入冲突，可继续原版或重载新版', async () => {
  const server = new MockServer(makeRules(401, 1))
  const loader = new ResumableRuleListLoader(server.fetcher, 200)
  await loader.start()
  assert.equal(loader.getState().revision, 1)

  // 断连期间服务端换版：402 条且顺序变化（201 移到最前），并出现同名新规则
  const oldRules = makeRules(401, 2, 'R')
  const moved = oldRules.splice(200, 1)[0]
  oldRules.unshift(moved)
  const duplicate = { id: 402, 规则名称: moved.规则名称, revision: 2 }
  server.bump([...oldRules, duplicate])

  // 恢复时仍带 revision=1：旧快照可读但带 stale 标记，续读不中断
  await loader.resume()
  const staleState = loader.getState()
  assert.equal(staleState.revision, 1, '续读结果仍属于旧版')
  assert.equal(staleState.currentRevision, 2)
  assert.equal(staleState.items.length, 400)

  // 模拟服务端在翻页中途换版：第 1 页仍是 rev1，第二页起只给 rev2
  const driftServer = new MockServer(makeRules(401, 1))
  const driftFetcher: PageFetcher = async (page, size, revision) => {
    if (page === 1) {
      return driftServer.fetcher(1, size, revision)
    }
    // 服务端换版后故意返回与所持版本不一致的响应
    driftServer.bump(makeRules(402, 2, 'N'))
    return driftServer.fetcher(page, size, driftServer.currentRevision)
  }
  const driftLoader2 = new ResumableRuleListLoader(driftFetcher, 200)
  await driftLoader2.start()
  assert.equal(driftLoader2.getState().revision, 1)
  const conflictPromise = awaitState(driftLoader2, 'version-conflict')
  await driftLoader2.resume()
  const conflictState = await conflictPromise
  assert.equal(conflictState.conflict?.kind, 'REVISION_STALE')
  assert.equal(conflictState.conflict?.heldRevision, 1)
  assert.equal(conflictState.items.length, 200, '冲突时已收记录仍然保留')

  // 同一个恢复结果中每条记录只能属于所标示版本，旧版清单与新版清单分别验证
  const coherent = new MockServer(makeRules(401, 1))
  const coherentLoader = new ResumableRuleListLoader(coherent.fetcher, 200)
  await coherentLoader.start()
  coherent.bump(makeRules(402, 2, 'N'))
  await coherentLoader.resume() // 第二页（旧快照，stale）
  await coherentLoader.resume() // 第三页
  const oldView = coherentLoader.getState()
  assert.equal(oldView.status, 'complete')
  assert.equal(oldView.revision, 1)
  assert.equal(oldView.items.length, 401, '同一个恢复结果只属于所标示的旧版')

  // 选择重载新版：从头拿一套全新且自洽的清单（402 条 = 两页 + 1 条）
  await coherentLoader.reloadLatest()
  await coherentLoader.resume() // 新版第二页
  await coherentLoader.resume() // 新版第三页（1 条）
  const newView = coherentLoader.getState()
  assert.equal(newView.status, 'complete')
  assert.equal(newView.revision, 2)
  assert.equal(newView.items.length, 402)
  assert.deepEqual(
    coherent.waterfall,
    [
      'page=1 rev=1', 'page=2 rev=1', 'page=3 rev=1',
      'page=1 rev=2', 'page=2 rev=2', 'page=3 rev=2',
    ],
  )
})

test('旧版本已不在服务端保留范围：冲突后选择继续原版仍被拦截，重载新版可恢复', async () => {
  const server = new MockServer(makeRules(401, 1))
  const fetcher: PageFetcher = async (page, size, revision) => {
    if (revision !== null && revision < server.currentRevision) {
      throw Object.assign(new Error('版本已清理'), {
        conflict: {
          kind: 'REVISION_MISSING',
          heldRevision: revision,
          currentRevision: server.currentRevision,
          changeNote: '旧版本已清理，请载入新版',
        },
      })
    }
    return server.fetcher(page, size, revision)
  }
  const loader = new ResumableRuleListLoader(fetcher, 200)
  await loader.start()
  server.bump(makeRules(402, 2, 'N'))

  const missingPromise = awaitState(loader, 'version-conflict')
  await loader.resume()
  const missing = await missingPromise
  assert.equal(missing.conflict?.kind, 'REVISION_MISSING')
  assert.equal(missing.items.length, 200, '已读记录在冲突后依旧保留')

  // 继续原版：服务端已无旧快照，仍会被拦截，不会拼版
  const againPromise = awaitState(loader, 'version-conflict')
  await loader.continueHeldRevision()
  const again = await againPromise
  assert.equal(again.conflict?.heldRevision, 1)

  // 重新载入新版：得到一套完整自洽的新清单
  await loader.reloadLatest()
  await loader.resume()
  await loader.resume()
  const state = loader.getState()
  assert.equal(state.status, 'complete')
  assert.equal(state.revision, 2)
  assert.equal(state.items.length, 402)
})

test('分页出现重复编号时中止，避免两版拼成完整清单', async () => {
  let call = 0
  const badFetcher: PageFetcher = async (page) => {
    call += 1
    if (page === 1) {
      return {
        items: [{ id: 1 }, { id: 2 }], total: 4, page: 1, size: 2,
        revision: 1, current_revision: 1,
      }
    }
    return {
      items: [{ id: 2 }, { id: 3 }], total: 4, page: 2, size: 2,
      revision: 1, current_revision: 1,
    }
  }
  const loader = new ResumableRuleListLoader(badFetcher, 2)
  await loader.start()
  await loader.resume()
  const state = loader.getState()
  assert.equal(state.status, 'failed')
  assert.ok(state.errorMessage.includes('重复编号 2'))
  assert.equal(state.items.length, 2, '重复页不得并入清单')
  assert.equal(call, 2)
})
