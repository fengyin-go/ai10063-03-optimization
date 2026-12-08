/**
 * 审查规则清单的可恢复分页加载器。
 *
 * 设计目标（对应断点续做需求）：
 * - 已经收到的页缓存在内存里，任何后续页失败都不会清空已读记录；
 * - 恢复时只请求“下一个未完成页”，第 1 页绝不重复传输；
 * - 首次响应拿到的 revision 会被固定，续读始终带同一版本，
 *   服务端据此返回同一快照，杜绝把两个版本的分页拼成一份清单；
 * - 恢复时若服务端提示集合已变（409 / stale），交给调用方选择
 *   “继续原版续读”或“重新载入新版”，两种结果各自只属于一个版本。
 */

export type RulePagePayload = {
  items: Array<Record<string, unknown>>
  total: number
  page: number
  size: number
  revision: number
  current_revision: number
  change_note?: string
  stale?: boolean
}

export type LoaderStatus = 'idle' | 'loading' | 'failed' | 'complete' | 'version-conflict'

export type VersionConflict = {
  kind: 'REVISION_MISSING' | 'REVISION_STALE'
  /** 中断时记录、仍想续读的版本。 */
  heldRevision: number
  /** 服务端当前版本。 */
  currentRevision: number
  changeNote: string
}

export type LoaderState = {
  status: LoaderStatus
  /** 已确认收到的全部条目，失败时也保留。 */
  items: Array<Record<string, unknown>>
  /** 本次清单固定的规则集合版本；尚未拿到第一页时为 null。 */
  revision: number | null
  currentRevision: number | null
  total: number
  pageSize: number
  /** 下一个需要请求的页码（失败页会保持不变，恢复即重试该页）。 */
  nextPage: number
  loadedPages: number[]
  errorMessage: string
  conflict: VersionConflict | null
  changeNote: string
}

export type PageFetcher = (page: number, size: number, revision: number | null) => Promise<RulePagePayload>

export type LoaderListener = (state: LoaderState) => void

export class ResumableRuleListLoader {
  readonly pageSize: number
  private readonly fetcher: PageFetcher
  private readonly listeners = new Set<LoaderListener>()

  private state: LoaderState = {
    status: 'idle',
    items: [],
    revision: null,
    currentRevision: null,
    total: 0,
    pageSize: 200,
    nextPage: 1,
    loadedPages: [],
    errorMessage: '',
    conflict: null,
    changeNote: '',
  }

  private inflight = false

  constructor(fetcher: PageFetcher, pageSize = 200) {
    this.fetcher = fetcher
    this.pageSize = pageSize
    this.state.pageSize = pageSize
  }

  getState(): LoaderState {
    // 返回浅拷贝，避免外部直接改写内部状态；items 为追加式累积，只读暴露。
    return { ...this.state, items: [...this.state.items], loadedPages: [...this.state.loadedPages] }
  }

  subscribe(listener: LoaderListener): () => void {
    this.listeners.add(listener)
    listener(this.getState())
    return () => this.listeners.delete(listener)
  }

  private emit(patch: Partial<LoaderState>) {
    this.state = { ...this.state, ...patch }
    const snapshot = this.getState()
    this.listeners.forEach((listener) => listener(snapshot))
  }

  /** 全新开始：请求第 1 页并固定版本。 */
  start(): Promise<void> {
    if (this.inflight) return Promise.resolve()
    this.inflight = true
    this.emit({ status: 'loading', errorMessage: '', conflict: null })
    return this.fetcher(1, this.pageSize, null)
      .then((payload) => this.acceptPage(payload))
      .catch((error: unknown) => this.fail(error))
      .finally(() => {
        this.inflight = false
      })
  }

  /**
   * 恢复加载：从 nextPage 接着请求，已收页与版本保持不变。
   * 第 1 页成功后 nextPage 至少为 2，因此恢复不会重复传输第 1 页。
   */
  resume(): Promise<void> {
    if (this.inflight) return Promise.resolve()
    if (this.state.status === 'complete') return Promise.resolve()
    this.inflight = true
    this.emit({ status: 'loading', errorMessage: '', conflict: null })
    return this.fetcher(this.state.nextPage, this.pageSize, this.state.revision)
      .then((payload) => this.guardRevision(payload))
      .then((payload) => this.acceptPage(payload))
      .catch((error: unknown) => this.fail(error))
      .finally(() => {
        this.inflight = false
      })
  }

  /** 放弃旧版，按当前最新版本从头载入一套自洽清单。 */
  reloadLatest(): Promise<void> {
    this.inflight = false
    this.state = {
      status: 'idle',
      items: [],
      revision: null,
      currentRevision: null,
      total: 0,
      pageSize: this.pageSize,
      nextPage: 1,
      loadedPages: [],
      errorMessage: '',
      conflict: null,
      changeNote: '',
    }
    return this.start()
  }

  /** 继续原版：清除冲突标记后按旧 revision 续读未完成页。 */
  continueHeldRevision(): Promise<void> {
    if (!this.state.conflict) return this.resume()
    const held = this.state.conflict.heldRevision
    this.emit({ conflict: null, status: 'idle', errorMessage: '' })
    this.state.revision = held
    return this.resume()
  }

  /** 收页：追加、去重校验、推进页码，保持同版本自洽。 */
  private acceptPage(payload: RulePagePayload) {
    const incomingIds = payload.items.map((item) => String(item.id))
    const known = new Set(this.state.items.map((item) => String(item.id)))
    const duplicate = incomingIds.find((id) => known.has(id))
    if (duplicate !== undefined) {
      this.fail(new Error(`分页返回重复编号 ${duplicate}，已中止以避免清单混版`))
      return
    }
    const loadedPages = [...this.state.loadedPages]
    if (!loadedPages.includes(payload.page)) loadedPages.push(payload.page)
    loadedPages.sort((a, b) => a - b)

    const items = [...this.state.items, ...payload.items]
    const nextState: Partial<LoaderState> = {
      items,
      total: payload.total,
      revision: payload.revision,
      currentRevision: payload.current_revision,
      changeNote: payload.change_note ?? '',
      loadedPages,
      errorMessage: '',
    }

    if (items.length >= payload.total) {
      nextState.nextPage = payload.page + 1
      nextState.status = 'complete'
    } else {
      nextState.nextPage = payload.page + 1
      nextState.status = 'idle'
    }
    this.emit(nextState)
  }

  /** 续读响应的版本必须与中断时固定的版本一致，否则判定为版本冲突。 */
  private guardRevision(payload: RulePagePayload): RulePagePayload {
    if (this.state.revision !== null && payload.revision !== this.state.revision) {
      const conflict: VersionConflict = {
        kind: 'REVISION_STALE',
        heldRevision: this.state.revision,
        currentRevision: payload.current_revision,
        changeNote: payload.change_note ?? '',
      }
      this.emit({ status: 'version-conflict', conflict })
      throw Object.assign(new Error('规则集合版本已变化'), { conflict })
    }
    if (payload.stale && this.state.status !== 'version-conflict') {
      // 服务端仍可提供旧快照，但提示当前集合已变：记录提示而不中断续读。
      this.emit({
        changeNote: payload.change_note ?? this.state.changeNote,
        currentRevision: payload.current_revision,
      })
    }
    return payload
  }

  private fail(error: unknown) {
    const conflict = (error as { conflict?: VersionConflict }).conflict
    if (conflict) {
      this.emit({ status: 'version-conflict', conflict, errorMessage: this.messageOf(error) })
      return
    }
    // 关键：失败只更新状态与提示，items / revision / nextPage 全部保留。
    this.emit({ status: 'failed', errorMessage: this.messageOf(error) })
  }

  private messageOf(error: unknown): string {
    return error instanceof Error ? error.message : '规则清单请求失败'
  }
}
