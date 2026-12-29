import type { Resource, View, Ref, Evidence, Scope, Limits } from './contract.generated'
import { refPath } from './api'

export const pages = ['首页', '空间', '运行', '智能体', '知识', '设置'] as const
export type Page = typeof pages[number]
export const names: Record<Resource['kind'], string> = {
  mandates:'项目责任', signals:'协调', facets:'记忆分类', disclosures:'定向授权', retrievals:'检索快照',
  recipes:'技能', licenses:'技能授权', invocations:'技能调用',
  intakes:'委托', proposals:'方案', applications:'建项回执', model_accounts:'模型账户', conversations:'私聊', connections:'模型连接', turns:'调用回执', identities:'长期身份', participations:'项目参与', spaces:'空间', missions:'目标', projects:'项目', teams:'团队', agents:'智能体', agent_specs:'规格',
  templates:'模板', graphs:'任务图', tasks:'任务', runs:'执行', decisions:'决策', reviews:'评审', messages:'消息',
  knowledge:'知识', knowledge_versions:'知识版本', snapshots:'输入快照', artifacts:'产物', budgets:'预算',
  approvals:'审批', effects:'动作', reconciliations:'核对单', reservations:'预留', capabilities:'能力',
  grants:'授权', workers:'执行器', system:'全局控制', health:'系统健康', outbox:'事件投递',
  schedules:'计划', occurrences:'触发', delegations:'委派', blackboard:'项目黑板',
}
export const scopeLabels: Record<Scope['kind'], string> = {
  global:'全局', space:'空间', mission:'目标', project:'项目', task:'任务', agent:'智能体',
}
const stateLabels: Record<string, string> = {
  open:'待协调', kept:'维持现状', rolled_back:'已回退',
  draft:'草稿',clarifying:'待澄清',review:'待审核',applied:'已建项',returned:'已退回',completed:'已完成', active:'启用', paused:'已暂停', archived:'已归档', provisioning:'准备中', ready:'就绪', pending:'待处理',
  running:'执行中', verifying:'待验证', blocked:'阻塞', succeeded:'已通过', failed:'失败', cancelled:'已取消',
  queued:'排队中', unknown:'结果未知', yielded:'已交还', stale:'已失效', proposed:'待核验', approved:'已批准',
  accepted:'已接受', rejected:'已驳回', consumed:'已消费', confirmed:'已确认', waiting_approval:'待审批',
  dispatching:'发送中', no_effect:'未发生', denied:'已拒绝', expired:'已过期', revoked:'已撤销', released:'已释放',
  pass:'通过', fail:'不通过', abstain:'弃权', superseded:'已替代', waiting:'等待', settled:'已结算', reserved:'已预留',
  capped:'估计核销', complete:'完整', partial:'部分', work:'执行', resume:'续做', dispatch:'派发', online:'正常',
}
export const label = (key: string) => stateLabels[key] ?? key
export const short = (id?: string | null) => id ? id.slice(0, 8) + '…' + id.slice(-4) : '—'
export const date = (v?: string | null) => v ? new Date(v).toLocaleString('zh-CN', {
  month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false,
}) : '—'
export const localDate = (v?: string | null) => {
  if (!v) return ''
  const time = new Date(v)
  return new Date(time.getTime() - time.getTimezoneOffset() * 60_000).toISOString().slice(0, 16)
}
export const utc = (v: string) => v ? new Date(v).toISOString() : null
export const title = (r: Resource) => {
  switch (r.kind) {
    case 'identities': case 'agents': case 'spaces': case 'projects': case 'teams': case 'workers': case 'templates': return r.data.name
    case 'signals': return ({conflict:'共享资源冲突',verification:'核验席位冲突',deadline:'截止时间临近',blocked:'执行阻塞',duplicate:'可能重复计算'})[r.data.family]
    case 'recipes':return r.data.name+' · v'+r.data.revision
    case 'facets':return r.data.context+' · v'+r.data.revision
    case 'licenses':return ({read:'只读',execute:'可执行',revoked:'已收回'})[r.data.permission]+' · 技能 '+short(r.data.recipe_id)
    case 'disclosures':return r.data.purpose+' · '+date(r.data.expires_at)+' 到期'
    case 'retrievals':return r.data.purpose+' · '+r.data.hits.length+' 项'
    case 'invocations':return '运行 v'+r.data.revision+' · '+r.data.summary
    case 'missions': case 'tasks': return r.data.objective
    case 'knowledge_versions': return r.data.body?.trim().slice(0, 70) || `知识版本 ${r.data.revision}`
    case 'connections': case 'capabilities': return r.data.alias
    case 'conversations': return '私聊 · '+date(r.data.created_at)+' · '+r.data.turn_count+' 轮'
    case 'intakes': return r.data.display_name||'委托 · '+short(r.id)
    case 'proposals': return '方案 v'+r.data.number+' · '+label(r.data.state)
    case 'applications': return (r.data.operation==='append'?'追加回执':'建项回执')+' · '+short(r.data.project_id)
    case 'turns': return (r.data.purpose==='coordination'?'跨项目协调':r.data.purpose==='probe'?'连接探测':r.data.purpose==='planning'?'规划':r.data.purpose==='execution'?'团队执行':'对话')+' · '+date(r.data.started_at)
    case 'messages': return r.data.body.slice(0, 72)
    case 'approvals': return r.data.summary
    case 'budgets': return `${scopeLabels[r.data.scope.kind]} · ${r.data.unit}`
    case 'artifacts': return `${r.data.mime} · ${r.data.size} B`
    case 'agent_specs': return `${r.data.spec.name} · v${r.data.revision}`
    case 'runs': return `${label(r.data.segment_kind)} #${r.data.attempt} · ${short(r.id)}`
    case 'system':case 'health':case 'outbox': return names[r.kind]
    default: return `${names[r.kind]} · ${short(r.id)}`
  }
}
export const resourceState = (r: Resource) => {
  if (r.kind === 'tasks' && r.data.stale || r.kind === 'artifacts' && r.data.stale) return 'stale'
  if (r.kind === 'missions' && r.data.complete) return 'succeeded'
  if ('state' in r.data) return r.data.state
  if ('status' in r.data) return typeof r.data.status === 'string' ? r.data.status : r.data.status.state
  if ('enabled' in r.data) return r.data.enabled ? 'active' : 'paused'
  if (r.kind==='disclosures'&&Date.parse(r.data.expires_at)<=Date.now()&&!r.data.revoked_at)return 'expired'
  if (r.kind === 'grants' || r.kind==='disclosures') return r.data.revoked_at ? 'revoked' : 'active'
  return ''
}
export const defaultLimits: Limits = {
  max_iterations:3, max_attempts:2, max_concurrency:1, timeout_seconds:90,
  max_children:0, max_depth:0, can_spawn:false, max_nodes:40, max_resume_segments:8, max_auto_seconds:600,
}
export const refOf = (r: Resource): Ref => {
  const kind = (Object.keys(refPath) as Ref['kind'][]).find(k => refPath[k] === r.kind)
  if (!kind) throw new Error('此资源不可用作引用。')
  return { kind, id:r.id, version:r.version }
}
export const artifactEvidence = (r: View<'artifacts'>): Evidence =>
  ({ kind:'artifact', id:r.id, version:r.version, sha256:r.data.sha256 })

const normalizedName=(name:string)=>name.normalize('NFKC').trim().toLowerCase()

export class Model {
  private profileNames=new Map<string,number>()
  private records = new Map<string, Resource>()
  private kinds = new Map<string, Resource[]>()
  constructor(readonly data: Resource[]) {
    for (const r of data) {
      if (r.kind === 'identities') {
        const key=normalizedName(r.data.name)
        this.profileNames.set(key,(this.profileNames.get(key)??0)+1)
      }
      this.records.set(r.kind + r.id, r)
      if (!this.kinds.has(r.kind)) this.kinds.set(r.kind, [])
      this.kinds.get(r.kind)!.push(r)
    }
  }
  all<K extends Resource['kind']>(kind: K) { return (this.kinds.get(kind) ?? []) as View<K>[] }
  find<K extends Resource['kind']>(kind: K, id?: string | null) {
    return id ? this.records.get(kind + id) as View<K> | undefined : undefined
  }
  resolve(r: Ref) { return refPath[r.kind] && this.find(refPath[r.kind]!, r.id) }
  sharedWith(version:View<'knowledge_versions'>, projectId?:string) {
    return version.data.shares.some(s=>s.target_project_id===projectId && !s.revoked_at &&
      (!s.expires_at || Date.parse(s.expires_at)>Date.now()))
  }
  visibleIn(version:View<'knowledge_versions'>, projectId?:string) {
    const item=this.find('knowledge',version.data.item_id)
    return !!item && (item.data.project_id===projectId || item.data.visibility==='global' ||
      this.sharedWith(version,projectId))
  }
  name(kind: Resource['kind'], id?: string | null) {
    const found = this.find(kind, id)
    if (found?.kind==='identities' && (this.profileNames.get(normalizedName(found.data.name))??0)>1)
      return found.data.name+' · '+short(found.id)
    return found ? title(found) : short(id)
  }
  graph(project?: View<'projects'>) {
    return this.all('graphs').find(x => x.data.project_id === project?.id && x.data.revision === project.data.graph_revision)?.data
  }
  within<K extends 'teams' | 'knowledge' | 'artifacts' | 'tasks' | 'messages' | 'blackboard' | 'facets' | 'recipes' | 'licenses' | 'invocations' | 'retrievals'>(kind: K, projectId?: string) {
    return this.data.filter(row => row.kind === kind && (!projectId || ('project_id' in row.data && row.data.project_id === projectId))) as View<K>[]
  }
  get directory() { return this.all('identities').filter(p=>!p.data.temporary_until) }
  get control() { return this.all('system')[0] }
  get health() { return this.all('health')[0] }
}
