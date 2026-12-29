import { basePath, contractVersion, operations } from './contract.generated'
import type { ArtifactImport, Command, Error as Failure, Event as Change, Evidence, Issue, Resource, SnapshotView } from './contract.generated'
import * as guard from 'virtual:closure-guards'

export class RequestError extends Error {
  readonly issues: Issue[]
  readonly status: number
  readonly trace?: string
  readonly code?: string
  constructor(message: string, status = 0, data?: Failure) {
    super(message)
    this.issues=data?.issues??[]
    this.status = status
    this.trace = data?.trace_id
    this.code = data?.code
  }
}
export const explain = (e: unknown) => e instanceof Error ? e.message : '未完成操作'
const issues = (items: Issue[]) => items.map(i => `${i.pointer} ${i.message}`).join(' · ')
const failure = (status: number, data: unknown) => {
  if (guard.Error(data)) {
    const hint = status === 409 ? '状态已变，请刷新后重新核对。'
      : status === 403 ? '访问受限。' : status === 410 ? '视图已过期。' : ''
    return new RequestError([...new Set([hint, data.message, issues(data.issues), data.code].filter(Boolean))].join(' '), status, data)
  }
  return new RequestError(`服务返回 HTTP ${status}，请核对本地服务状态。`, status)
}

export const refPath: Partial<Record<Change['subject']['kind'], Resource['kind']>> = {
  mandate:'mandates', signal:'signals', facet:'facets', disclosure:'disclosures', retrieval:'retrievals',
  recipe:'recipes', license:'licenses', invocation:'invocations',
  intake:'intakes',proposal:'proposals',application:'applications',model_account:'model_accounts', conversation:'conversations', connection:'connections', turn:'turns', identity:'identities', participation:'participations', space:'spaces', mission:'missions', project:'projects', team:'teams', agent:'agents',
  task:'tasks', run:'runs', decision:'decisions', review:'reviews', artifact:'artifacts',
  knowledge_item:'knowledge', knowledge_version:'knowledge_versions', message:'messages',
  approval:'approvals', effect:'effects', reconciliation:'reconciliations', budget:'budgets',
  grant:'grants', capability:'capabilities', worker:'workers', snapshot:'snapshots', system:'system',
  reservation:'reservations', delegation:'delegations', spec:'agent_specs', template:'templates', outbox:'outbox',
}

export async function* decodeEvents(stream: ReadableStream<Uint8Array>) {
  const reader = stream.getReader()
  const decoder = new TextDecoder('utf-8', { fatal: true })
  let buffer = ''
  try {
    for (;;) {
      const { value, done } = await reader.read()
      if (done) return
      buffer += decoder.decode(value, { stream: true })
      let match: RegExpExecArray | null
      while ((match = /\r?\n\r?\n/.exec(buffer))) {
        const frame = buffer.slice(0, match.index)
        buffer = buffer.slice(match.index + match[0].length)
        const fields = frame.split(/\r?\n/).map(line => {
          const split = line.indexOf(':')
          return split < 0 ? [line, ''] : [line.slice(0, split), line.slice(split + 1).replace(/^ /, '')]
        })
        const lines = (name: string) => fields.filter(([k]) => k === name).map(([, v]) => v)
        if (lines('data').length === 0) continue
        const event: unknown = JSON.parse(lines('data').join('\n'))
        if (!guard.Event(event) || lines('id').at(-1) !== String(event.seq) || lines('event').at(-1) !== event.type) {
          throw new RequestError('事件帧无效，需要重新同步。', 410)
        }
        yield event
      }
      if (buffer.length > 1_048_576) throw new RequestError('事件帧过大，需要重新同步。', 410)
    }
  } finally {
    await reader.cancel().catch(() => undefined)
  }
}

type RequestOptions = { body?: unknown, token?: string, key?: string, signal?: AbortSignal, cursor?: number }
export class Api {
  private csrf = ''
  private signal = new AbortController()
  onExpired?: () => void
  reset() {
    this.signal.abort()
    this.signal = new AbortController()
    this.csrf = ''
  }
  private async request(path: string, { body, token, key, signal, cursor }: RequestOptions = {}) {
    const headers = new Headers({ 'X-Closure-Contract': contractVersion })
    if (body !== undefined) headers.set('Content-Type', 'application/json')
    if (token) headers.set('X-CSRF-Token', token)
    if (key) headers.set('Idempotency-Key', key)
    if (cursor !== undefined) {
      headers.set('Accept', 'text/event-stream')
      headers.set('Last-Event-ID', String(cursor))
    }
    const controls = [this.signal.signal]
    if (signal) controls.push(signal)
    if (cursor === undefined) controls.push(AbortSignal.timeout(path===operations.addNativeCredential.path?110000:30000))
    const response = await fetch(basePath + path, {
      headers, method: body === undefined ? 'GET' : 'POST',
      body: body !== undefined ? JSON.stringify(body) : undefined,
      credentials: 'same-origin', cache: 'no-store', redirect: 'error', signal: AbortSignal.any(controls),
    }).catch(error => {
      if (error instanceof DOMException && error.name === 'AbortError') throw error
      throw new RequestError(body !== undefined
        ? '连接中断，提交结果尚未确认。请先刷新核对，不要重复创建。'
        : '无法连接本地服务，请检查服务是否运行。')
    })
    if (!response.ok) {
      const problem = failure(response.status, await response.json().catch(() => null))
      if (response.status === 401 && path !== operations.pairOwner.path) this.onExpired?.()
      throw problem
    }
    return response
  }
  async conversation(identity:string, thread:string, signal?:AbortSignal) {
    const path=operations.getConversation.path.replace('{identity_id}',identity).replace('{conversation_id}',thread)
    const value:unknown=await (await this.request(path,{signal})).json()
    if(!guard.ConversationHistory(value)||value.identity_id!==identity||value.conversation_id!==thread)
      throw new RequestError('此身份无法读取该会话。')
    return value
  }
  async intake(id:string,proposal?:string,signal?:AbortSignal){
    const path=operations.getIntake.path.replace('{intake_id}',id)+(proposal?'?proposal_id='+encodeURIComponent(proposal):'')
    const value:unknown=await (await this.request(path,{signal})).json()
    const { IntakeDetail } = await import('virtual:closure-intake')
    if(!IntakeDetail(value)||value.intake_id!==id||(proposal&&value.review?.id!==proposal))
      throw new RequestError('无法核对委托和方案版本。')
    return value
  }
  async quote(id:string,connection:string){
    const path=operations.getPlanningQuote.path.replace('{intake_id}',id).replace('{connection_id}',connection)
    const value:unknown=await (await this.request(path)).json()
    const { PlanningQuote } = await import('virtual:closure-intake')
    if(!PlanningQuote(value)||value.intake_id!==id||value.connection_id!==connection)
      throw new RequestError('无法核对拟案接收范围。')
    return value
  }
  async models() {
    const result:unknown=await (await this.request(operations.getModelDirectory.path)).json()
    if(!guard.ModelDirectory(result))throw new RequestError('无法核对模型目录。')
    return result
  }
  async nativeCredential(provider:'deepseek'|'openai',key=crypto.randomUUID()){
    const result:unknown=await (await this.request(operations.addNativeCredential.path,{body:{provider},token:this.csrf,key})).json()
    if(!guard.KeyHandle(result)||result.provider!==provider)throw new RequestError('密钥引用与提供商不一致。')
    return result
  }
  async gateway() {
    const result:unknown=await (await this.request(operations.getDialogueGateway.path)).json()
    if(!guard.DialogueGateway(result)) throw new RequestError('无法核对本机模型连接策略。')
    return result
  }
  async materials(identity:string, project:string) {
    const path=operations.getIdentityMaterials.path.replace('{identity_id}',identity).replace('{project_id}',project)
    const result:unknown=await (await this.request(path)).json()
    if(!guard.IdentityMaterials(result)||result.identity_id!==identity||result.project_id!==project)
      throw new RequestError('项目参与信息已变化。')
    return result
  }
  async pair(token: string) {
    await this.request(operations.pairOwner.path, { body: { pairing_token: token } })
  }
  async authenticate() {
    const result: unknown = await (await this.request(operations.getCsrf.path)).json()
    if (!guard.Csrf(result)) throw new RequestError('会话校验响应无效。')
    this.csrf = result.csrf_token
  }
  async snapshot(): Promise<SnapshotView> {
    const resources: Resource[] = []
    const cursors = new Set<string>()
    const seen = new Set<string>()
    let first: SnapshotView | undefined
    const query = new URLSearchParams({ limit: '200' })
    for (;;) {
      const page: unknown = await (await this.request(operations.getSnapshot.path + '?' + query)).json()
      if (!guard.SnapshotView(page)) throw new RequestError('快照格式异常。请核对服务端契约版本。')
      first ??= page
      if (page.view_id !== first.view_id || page.as_of_cursor !== first.as_of_cursor ||
          page.scope.kind !== first.scope.kind || page.scope.id !== first.scope.id) {
        throw new RequestError('快照已变化，需要重新同步。', 410)
      }
      for (const row of page.resources) {
        const key = row.kind + row.id
        if (seen.has(key)) throw new RequestError('快照存在重复资源。', 410)
        seen.add(key)
        resources.push(row)
      }
      if (page.next_cursor === null) {
        if (page.coverage !== 'complete') throw new RequestError('快照未完整返回，正在重新读取。', 410)
        if(first.portfolio && first.portfolio.watermark!==page.as_of_cursor)
          throw new RequestError('待办与项目快照版本不一致。',410)
        return { ...page, resources, portfolio:first.portfolio }
      }
      if (cursors.has(page.next_cursor)) throw new RequestError('分页游标已失效。', 410)
      cursors.add(page.next_cursor)
      query.set('view_id', first.view_id)
      query.set('cursor', page.next_cursor)
    }
  }
  async resource(kind: Resource['kind'], id: string) {
    const path = operations.getResource.path.replace('{kind}', kind).replace('{id}', encodeURIComponent(id))
    const data: unknown = await (await this.request(path)).json()
    if (!guard.Resource(data) || data.kind !== kind || data.id !== id) throw new RequestError('资源身份或版本无效。', 410)
    return data
  }
  async *events(cursor: number, signal: AbortSignal, connected: () => void) {
    const response = await this.request(operations.streamEvents.path, { cursor, signal })
    if (!response.body || !response.headers.get('Content-Type')?.startsWith('text/event-stream')) {
      throw new RequestError('本地服务尚未就绪。')
    }
    connected()
    yield* decodeEvents(response.body)
  }
  private async validate(command: Command) {
    const { Command: validate } = await import('virtual:closure-actions')
    if (!validate(command)) {
      const item = validate.errors?.[0]
      throw new RequestError(`字段不符合契约 · ${item?.instancePath} ${item?.message}`, 422)
    }
    if (!this.csrf) throw new RequestError('请重新配对。', 401)
  }
  async preview(command: Command) {
    await this.validate(command)
    const data: unknown = await (await this.request(operations.previewCommand.path, { body: command, token: this.csrf })).json()
    if (!guard.Preview(data)) throw new RequestError('预览响应格式异常。')
    if (!data.valid) throw new RequestError(issues(data.issues) || '变更未通过校验。', 422)
    return data
  }
  async submit(command: Command, key = crypto.randomUUID()) {
    await this.validate(command)
    const data: unknown = await (await this.request(operations.submitCommand.path, { body: command, token: this.csrf, key })).json()
    if (!guard.CommandResult(data)) throw new RequestError('回执不完整。请先刷新核对结果。')
    return data
  }
  async upload(projectId: string, file: File, key = crypto.randomUUID()) {
    if (!file.size || file.size > 1_048_576) throw new RequestError('请选择 1 字节至 1 MiB 的文件。', 422)
    const bytes = new Uint8Array(await file.arrayBuffer())
    let binary = ''
    for (let start = 0; start < bytes.byteLength; start += 8192) {
      binary += String.fromCharCode(...bytes.subarray(start, start + 8192))
    }
    const body: ArtifactImport = { project_id: projectId, mime: file.name.toLowerCase().endsWith('.csv') ? 'text/csv' :
      file.type || 'application/octet-stream', source: file.name, data_base64: btoa(binary) }
    const data: unknown = await (await this.request(operations.importArtifact.path,
      { body, token: this.csrf, key })).json()
    if (!guard.ArtifactRef(data) || data.size !== bytes.length || data.sha256 !== await digest(bytes.buffer)) {
      throw new RequestError('文件摘要不匹配，请先核对服务端记录。')
    }
    return data
  }
  async content(evidence: Evidence, reviewId?: string) {
    const path = reviewId
      ? operations.readReviewEvidence.path.replace('{review_id}', encodeURIComponent(reviewId))
      : operations.getArtifactContent.path
    const query = reviewId ? '?' + new URLSearchParams({ kind: evidence.kind, version: String(evidence.version) }) : ''
    const response = await this.request(path.replace('{id}', encodeURIComponent(evidence.id)) + query)
    const bytes = await response.arrayBuffer()
    if (await digest(bytes) !== evidence.sha256) throw new RequestError('文件与证据摘要不一致，已停止读取。')
    return bytes
  }
}
async function digest(data: ArrayBuffer) {
  const result = await crypto.subtle.digest('SHA-256', data)
  return Array.from(new Uint8Array(result), b => b.toString(16).padStart(2, '0')).join('')
}
