import { Api, explain, refPath, RequestError } from './api'
import type { Command, Event as Change, Resource, SnapshotView } from './contract.generated'
import { retiredWorker } from './retirement'

export interface SessionState {
  state: 'checking' | 'unpaired' | 'offline' | 'ready' | 'syncing'
  error: string
  version: number
  data: Resource[]
  cursor: number
  coverage?: SnapshotView['coverage']
  portfolio?: SnapshotView['portfolio']
  events: Change[]
  connected: boolean
}

const empty = (): SessionState => ({
  state: 'checking', error: '', version: 0, data: [], cursor: 0, events: [], connected: false,
})

/** Keep a single session in memory. Identity loss discards the entire tree,
 * including pending previews, selected files and review text in React. */
export class Workspace {
  readonly api = new Api()
  private current = empty()
  private listeners = new Set<() => void>()
  private stream?: AbortController
  private retry?: number
  private attempt = 0
  private generation = 0
  private queue: Promise<void> = Promise.resolve()
  private seen = new Set<string>()

  constructor() {
    this.api.onExpired = () => this.clear('unpaired')
    window.addEventListener('offline', () => {
      if (this.current.data.length) this.recover(new RequestError('网络离线，正在等待重新连接。'))
    })
    window.addEventListener('online', () => {
      if (this.current.state !== 'offline') return
      window.clearTimeout(this.retry)
      if (!this.current.data.length) void this.connect()
      else void this.listen()
    })
  }
  get = () => this.current
  subscribe = (listener: () => void) => {
    this.listeners.add(listener)
    return () => { this.listeners.delete(listener) }
  }
  private patch(next: Partial<SessionState>) {
    this.current = { ...this.current, ...next }
    this.listeners.forEach(onChange => onChange())
  }
  private clear(state: SessionState['state'], error = '') {
    this.generation++
    this.api.reset()
    this.stream?.abort()
    window.clearTimeout(this.retry)
    this.seen.clear()
    this.queue = Promise.resolve()
    this.patch({ ...empty(), state, error, version: this.current.version + 1, coverage: undefined, portfolio: undefined })
  }
  async connect(token?: string) {
    this.clear('checking')
    const generation = this.generation
    try {
      if (token !== undefined) await this.api.pair(token)
      await this.api.authenticate()
      if (generation === this.generation) await this.refresh()
    } catch (e) {
      if (generation !== this.generation) return
      this.clear(token !== undefined ? 'unpaired' : 'offline', explain(e))
    }
  }
  stop() { this.clear('checking') }
  private serialize(operation: () => Promise<void>) {
    const generation = this.generation
    const next = this.queue.then(() => generation === this.generation ? operation() : undefined)
    this.queue = next.catch(() => undefined)
    return next
  }
  private async snapshot() {
    const generation = this.generation
    const response = await this.api.snapshot()
    if (generation !== this.generation) return
    if (response.as_of_cursor < this.current.cursor) throw new RequestError('快照早于已应用的事件。', 410)
    this.patch({
      state: 'ready', data: response.resources, portfolio: response.portfolio, cursor: response.as_of_cursor, coverage: response.coverage, error: '',
    })
  }
  async refresh() {
    const generation = this.generation
    try {
      await this.serialize(() => this.snapshot())
      if (generation === this.generation && !this.stream) void this.listen()
    } catch (e) {
      if (generation === this.generation) this.recover(e, true)
    }
  }
  private recover(e: unknown, reload = false) {
    const code = e instanceof RequestError ? e.status : 0
    if (code === 401) return this.clear('unpaired')
    if (code === 403) return this.clear('offline', '访问已被撤销，请重新验证。')
    if (code === 410) {
      this.clear('syncing', '游标已失效，正在重建视图。')
      reload = true
    } else {
      this.patch({ connected: false, state: 'offline', error: explain(e) })
      if (this.stream) this.stream.abort()
      this.stream = undefined
    }
    window.clearTimeout(this.retry)
    const delay = Math.min(15_000, 500 * 2 ** Math.min(this.attempt++, 5))
    this.retry = window.setTimeout(() => {
      if (code === 410 || !this.current.data.length) void this.connect()
      else if (reload) void this.refresh()
      else void this.listen()
    }, delay)
  }
  private async listen() {
    if (this.stream) return
    const generation = this.generation
    const controller = new AbortController()
    this.stream = controller
    try {
      for await (const event of this.api.events(this.current.cursor, controller.signal, () => {
        if (generation === this.generation) {
          this.patch({ connected: true, state: 'ready', error: '' })
          this.attempt = 0
        }
      })) {
        if (generation !== this.generation) return
        if (this.seen.has(event.event_id)) continue
        // A change in authorization can invalidate the entire projection.
        // Never keep a previous cached view visible while re-authenticating.
        // Automatic cleanup invalidates the worker, not the owner's credentials.
        // Only an identified terminal batch may use the full snapshot path in apply().
        const revoked = event.payload.state === 'revoked' && (event.type === 'grant.changed' ||
          (event.type === 'worker.changed' && !retiredWorker(event, this.current.data)))
        if (revoked || event.type === 'knowledge.changed' &&
            /revok|撤销/.test([event.payload.state, event.payload.reason].join(' '))) {
          void this.connect()
          return
        }
        await this.serialize(() => this.apply(event))
      }
      throw new RequestError('事件流已断开，正在重新连接。')
    } catch (e) {
      if (generation === this.generation && !controller.signal.aborted) this.recover(e)
    } finally {
      if (this.stream === controller) this.stream = undefined
    }
  }
  private remember(event: Change) {
    if (this.seen.has(event.event_id)) return
    this.seen.add(event.event_id)
    if (this.seen.size > 512) this.seen.delete(this.seen.values().next().value!)
    this.patch({ cursor: Math.max(this.current.cursor, event.seq), events: [event, ...this.current.events].slice(0, 40) })
  }
  private async apply(event: Change) {
    // A command reply or a compound event can race ahead with a newer
    // snapshot. Only append the receipt here. Never roll back the view.
    if (event.seq <= this.current.cursor) return this.remember(event)
    const generation = this.generation
    const refs = [event.subject, ...event.payload.refs]
    const latest = new Map(refs.map(item => [item.kind + item.id, item]))
    // Unaddressable/compound projections (for example a new graph) require
    // the consistent read endpoint. Smaller updates swap all refs together.
    if (this.current.portfolio || latest.size > 12 || refs.some(v => !refPath[v.kind]) ||
        ['graph.revised', 'project.changed', 'snapshot.invalidated', 'knowledge.changed', 'review.changed', 'delegation.created', 'worker.changed'].includes(event.type)) {
      await this.snapshot()
    } else {
      try {
        const updates = await Promise.all([...latest.values()].map(async ref => {
          const resource = await this.api.resource(refPath[ref.kind]!, ref.id)
          if (resource.version < ref.version) throw new RequestError('读取到过期版本。', 410)
          return resource
        }))
        if (generation !== this.generation) return
        const view = new Map(this.current.data.map(x => [x.kind + x.id, x]))
        for (const item of updates) {
          const previous = view.get(item.kind + item.id)
          if (!previous || previous.version <= item.version) view.set(item.kind + item.id, item)
        }
        this.patch({ data: [...view.values()] })
      } catch (e) {
        if (!(e instanceof RequestError) || e.status !== 404) throw e
        await this.snapshot()
      }
    }
    if (generation !== this.generation) return
    this.remember(event)
  }
  async commit(command: Command, key?: ReturnType<typeof crypto.randomUUID>) {
    if (this.current.state !== 'ready' && !(command.type === 'system.pause' && command.payload.paused)) {
      throw new RequestError('数据尚未同步，请刷新后核对。')
    }
    const result = await this.api.submit(command, key)
    await this.refresh()
    return result
  }
}
