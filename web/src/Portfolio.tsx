import {useState, type ReactNode} from 'react'
import {ArrowUpRight,ChevronRight,Clock3,GitFork,MessagesSquare,Route,ShieldCheck,TriangleAlert} from 'lucide-react'
import {date,label,short,title,type Model} from './model'
import type {Portfolio,PortfolioTodo,PortfolioUsage,QueueEntry,Resource,View} from './contract.generated'
import {ActionForm,Button,Empty,Entries,Entry,Field,Info,Options,Pill,Section,str,useApp} from './ui'
import {price} from './Connections'
import './portfolio.css'

type Signal=View<'signals'>
export const issues={conflict:'共享资源冲突',verification:'核验席位冲突',deadline:'截止时间临近',blocked:'执行阻塞',duplicate:'可能重复计算'}
const methods:Record<string,string>={'table.difference':'分组复算','table.reproduce':'科研复现','sandbox.patch':'工程修复',
  'sandbox.inspect':'独立复核','text.read':'摘录','brief.read':'起草','handoff.read':'综合交付',local:'本地执行'}

export function todoFor(model:Model,p:Portfolio,pid:string){
  return p.todos.filter(t=>t.project_id===pid||t.kind==='signals'&&model.find('signals',t.id)?.data.subjects.some(x=>x.project_id===pid))
}

export function stateOf(model:Model,row:QueueEntry){
  if(row.state==='ready'&&model.find('mandates',row.project_id)?.data.hold)return '待放行'
  if(row.state==='ready'&&row.blocked_by.length)return '等待资源'
  return label(row.state)
}

export function Reference({k,id,children}:{k:Resource['kind'],id?:string|null,children?:ReactNode}){
  const {model,inspect}=useApp()
  const row=model.find(k,id)
  return row?<button type="button" className="link pf-link" onClick={()=>inspect(row)}>{children??model.name(k,id)}<ArrowUpRight size={13}/></button>:<>—</>
}

export function Attention(){
  const {model,session,inspect,go}=useApp()
  const p=session.portfolio
  if(!p)return null
  const recent=model.all('signals').filter(s=>s.data.state==='open'||s.data.state==='kept'&&s.data.subjects.some(sub=>model.find('mandates',sub.project_id)?.data.hold))
  const issue=recent.find(s=>['conflict','verification'].includes(s.data.family))??recent[0]
  if(!issue&&!p.todos.length)return null
  return <div className="pf-signal" aria-label="需要你决定">
    {issue?<button type="button" className="pf-highlight" onClick={()=>inspect(issue)}>
      <TriangleAlert size={17}/><b>{issue.data.state==='kept'?'等待新时序':issues[issue.data.family]}</b>
      <span>{issue.data.identity_id?model.name('identities',issue.data.identity_id)+' · ':''}
        {issue.data.subjects.map(s=>model.name('projects',s.project_id)).join(' / ')}</span>
      <strong>查看协调<ChevronRight size={15}/></strong>
    </button>:<span>有工作需要你确认</span>}
    <Button tone="quiet" onClick={()=>go('运行')}>全局待办 · {p.todos.length}<ArrowUpRight/></Button>
  </div>
}

function Meter({rows}:{rows:PortfolioUsage[]}){
  const known=rows.filter(t=>t.input_tokens!==null&&t.output_tokens!==null)
  const tokens=known.reduce((n,t)=>n+t.input_tokens!+t.output_tokens!,0)
  const unknown=rows.length-known.length
  const spent=rows.every(t=>t.estimated!==null)?price(rows.reduce((n,t)=>n+t.estimated!,0)):'未知'
  return <span className="pf-meter">
    <span>{rows.length} 次调用</span>
    <span>{known.length||!rows.length?tokens.toLocaleString()+' Token':'Token 未知'}{unknown>0&&known.length>0?' + '+unknown+' 次未知':''}</span>
    <span>估算 {spent}</span>
    <span>占额 {price(rows.reduce((n,t)=>n+(t.reserved??0),0))}</span>
  </span>
}

const group=(t:PortfolioTodo)=>({signals:'协调',proposals:'方案',intakes:'方案',reviews:'评审',applications:'交付',approvals:'动作',
  turns:'未决',effects:'动作',reconciliations:'未决',recipes:'技能',mandates:'权限',tasks:'权限'} as Record<string,string>)[t.kind]??'其他'
function Todo({t}:{t:PortfolioTodo}){
  const {model}=useApp()
  const row=model.find(t.kind as Resource['kind'],t.id)
  if(!row)return null
  const targets=row.kind==='signals'?row.data.subjects.map(s=>model.name('projects',s.project_id)).join(' / '):
    t.project_id?model.name('projects',t.project_id):title(row)
  return <Entry item={row} heading={t.title+' · '+targets} note={group(t)+' · '+date(t.at)+' · '+short(t.id)} extra={<Pill state="pending">待处理</Pill>}/>
}

export function PortfolioPanel(){
  const {model,session}=useApp()
  const [scope,scopeTo]=useState('')
  const [filter,show]=useState('')
  const [period,range]=useState('今天')
  const p=session.portfolio
  if(!p)return null
  const all=scope?todoFor(model,p,scope):p.todos
  const visible=all.filter(t=>!filter||group(t)===filter)
  const projects=model.all('projects').filter(r=>!scope||scope===r.id)
  const today=new Date(p.at)
  const meters=p.usage.filter(r=>period==='全部'||(period==='今天'?new Date(r.at).toDateString()===today.toDateString():
    Date.parse(r.at)>=today.getTime()-7*86400000))
  const lines=p.queue.filter(q=>(!scope||q.project_id===scope)&&!['succeeded','cancelled','failed'].includes(q.state))
  const diag=p.diagnostic
  const stats=(id:string|null)=>{
    const items=meters.filter(t=>t.project_id===id)
    return <div className="pf-bill" key={id??'*'}>
      {id?<Reference k="projects" id={id}/>:<b>协调、私聊与未归属调用</b>}
      <Meter rows={items}/>
    </div>
  }
  const slots=p.capacity.filter(x=>['global','review','context'].includes(x.key))
  return <div className="pf-panel">
    <Section title={'全局待办 · '+p.todos.length} compact action={<>
      <select aria-label="待办项目范围" value={scope} onChange={e=>scopeTo(e.target.value)}><Options items={model.all('projects')} placeholder="全部项目"/></select>
      <select aria-label="待办类别" value={filter} onChange={e=>show(e.target.value)}>
        <option value="">全部类别</option>{['协调','方案','交付','权限','动作','评审','技能','未决'].map(x=><option key={x}>{x}</option>)}
      </select></>}>
      {session.state!=='ready'&&<p className="notice">连接中断，以下为上次同步的快照。</p>}
      <div className="pf-sub">当前筛选 {visible.length} 项 · 快照 #{p.watermark}</div>
      <div className="entries">{visible.length?visible.map(t=><Todo key={t.kind+t.id} t={t}/>):<Empty>当前范围没有待办</Empty>}</div>
    </Section>
    <Section title="共享队列" action={<small>{p.policy==='legacy'?'原始规则':p.policy==='quick'?'优先满足约束 · 达到预测上限即停':'优先满足约束 · 限时改进'}</small>}>
      <div className="pf-meter">{slots.map(s=><span key={s.key}>{{global:'执行中及排队',context:'上下文',review:'核验并发上限'}[s.key]} {s.key==='review'?s.limit:s.used+' / '+s.limit}</span>)}</div>
      {lines.length?<div className="entries">{lines.map(r=><Entry key={r.task_id} item={model.find('tasks',r.task_id)!}
        heading={model.name('projects',r.project_id)+' · '+model.name('tasks',r.task_id)}
        note={[model.name('identities',r.identity_id),...r.why,'已等 '+r.waiting_seconds+' 秒'].join(' · ')}
        extra={<Pill state={r.state}>{stateOf(model,r)}</Pill>}/>)}</div>:<p className="muted">当前没有待执行任务</p>}
      {diag&&<details><summary>最近一次调度</summary>
        <p>{({rules:'沿用原有规则',owner:'你已指定时序',rollout:'比较可行时序'} as Record<string,string>)[diag.strategy]} · {({
          missing:'观察不足',legacy:'已启用回退',aging:'长等待优先',single:'无需跨项目比较',time_limit:'已达计算时限',approved:'已批准的优先项',all_on_time:'预计全部按期',forecast_bound:'已达到当前工时预测下的上限',rollout:'比较核验完成时间',capacity:'资源暂满',handoff:'正在交接',unsupported:'沿用原有规则',invalid_choice:'候选已变化',invalid_calendar:'排程输入已变化',deadline:'缺少期限',incomplete:'观察不完整',dependency:'依赖未就绪'
        } as Record<string,string>)[diag.reason]??diag.reason}</p>
        <small>比较 {diag.evaluations} 项 · 计算 {(diag.duration_us/1000).toFixed(2)} ms{diag.first_us>0?' · 首个可行候选 '+(diag.first_us/1000).toFixed(2)+' ms':''}</small>
      </details>}
    </Section>
    <Section title="模型用量" action={<select aria-label="用量时段" value={period} onChange={e=>range(e.target.value)}>
      {['今天','过去 7 天','全部'].map(x=><option key={x}>{x}</option>)}</select>}>
      <small>按本地时间 · 估算采用调用时价格。占额为已发出请求的费用上限，含失败和未决。</small>
      <div className="pf-bills">{projects.map(r=>stats(r.id))}{!scope&&stats(null)}</div>
      <div className="pf-total">合计 <Meter rows={meters.filter(t=>!scope||t.project_id===scope)}/></div>
    </Section>
  </div>
}

export function ProjectPortfolio({pid}:{pid:string}){
  const {model,session,open}=useApp()
  const p=session.portfolio
  if(!p)return null
  const row=model.find('mandates',pid)
  const members=model.all('participations').filter(m=>m.data.project_id===pid&&m.data.state==='active')
  const notices=todoFor(model,p,pid)
  const held=p.holds.filter(h=>h.project_id===pid)
  return <div className="stack pf-block">
    <h3>项目责任与用量</h3>
    <Info rows={[['主责',row?.data.lead_id?<Reference k="identities" id={row.data.lead_id}/>:'未指派'],
      ['执行',row?.data.hold?'等待放行':'按约定调度'],['权重',row?.data.weight??1],
      ['协调摘要',row?.data.summary?'已允许最小摘要':'不共享'],['待办',notices.length],
      ['执行预留',held.reduce((n,h)=>n+h.calls,0)+' 次 · '+price(held.reduce((n,h)=>n+h.micro,0))]]}/>
    <small>本项目全部时段</small><Meter rows={p.usage.filter(u=>u.project_id===pid)}/>
    <Button onClick={()=>open('项目责任与调度',<EditMandate pid={pid} row={row}/>)}>调整负责人和调度</Button>
    {row&&row.data.history.length>0&&<Reference k="mandates" id={pid}>交接记录 · {row.data.history.length}</Reference>}
    {members.map(m=><Entry key={m.id} item={m} heading={model.name('identities',m.data.identity_id)} note={m.data.role||'项目成员'}/>)}
    {notices.map(t=><Todo key={t.kind+t.id} t={t}/>)}
  </div>
}

function EditMandate({pid,row}:{pid:string,row?:View<'mandates'>}){
  const {model}=useApp()
  const d=row?.data
  const seats=new Set(model.all('participations').filter(t=>t.data.project_id===pid&&t.data.state==='active').map(t=>t.data.identity_id))
  const people=model.all('identities').filter(t=>seats.has(t.id)||d?.lead_id===t.id)
  return <ActionForm submit="保存责任与调度" build={f=>({type:'mandate.configure',expected_version:row?.version??null,
    payload:{project_id:pid,lead_id:str(f,'lead')||null,weight:Number(str(f,'weight')),hold:f.has('hold'),summary:f.has('summary')}})}>
    <p>{model.name('projects',pid)} · 交接保留未决事项。新负责人仍需单独取得执行授权。</p>
    <Field name="项目主责"><select name="lead" defaultValue={d?.lead_id??''}><Options items={people} placeholder="暂不指定"/></select></Field>
    <Field name="按期交付权重"><input type="number" name="weight" min="1" max="100" defaultValue={d?.weight??1} required/></Field>
    <label className="check"><input name="hold" type="checkbox" defaultChecked={d?.hold}/>暂缓新派发，在途任务继续执行</label>
    <label className="check"><input name="summary" type="checkbox" defaultChecked={d?.summary}/>允许 CEO 咨询时只读取匿名阶段、接单渠道、期限、权重及待办数量</label>
  </ActionForm>
}

export function MandateHistory({row}:{row:View<'mandates'>}){
  const {model}=useApp()
  return <><Reference k="projects" id={row.data.project_id}/>
    <ProjectPortfolio pid={row.data.project_id}/>
    {row.data.history.map((h,i)=><details key={i}><summary>{date(h.at)} · 未决 {h.outstanding.length} 项</summary>
      <p>{model.name('identities',h.previous_id)} → {model.name('identities',h.next_id)}</p>
      <Entries items={h.outstanding.map(r=>model.resolve(r)).filter((r):r is Resource=>!!r)}/></details>)}
  </>
}

export function Role({row}:{row:View<'participations'>}){
  const {open,model}=useApp()
  return row.data.state==='active'?<><ActionForm compact submit="更新分工" build={f=>({type:'participation.role',expected_version:row.version,
    payload:{participation_id:row.id,role:str(f,'role')}})}>
    <Field name="本项目中的角色"><input key={row.id} name="role" required maxLength={120} defaultValue={row.data.role}/></Field>
    <small>只更新分工说明，不授予工具权限。</small>
  </ActionForm>
    <Button tone="quiet" onClick={()=>open('撤销项目参与',<ActionForm danger submit="确认撤销参与"
        build={()=>({type:'participation.revoke',expected_version:row.version,payload:{participation_id:row.id}})}>
        <p>撤销 {model.name('identities',row.data.identity_id)} 在 {model.name('projects',row.data.project_id)} 的参与和读取权限。其他项目不受影响。</p>
      </ActionForm>)}>撤销项目参与</Button>
  </>:null
}

export function TaskQueue({id}:{id:string}){
  const {session,model}=useApp()
  const q=session.portfolio?.queue.find(t=>t.task_id===id)
  if(!q)return null
  return <div className="stack pf-block">
    <h3>{methods[q.lane]??q.lane} · {stateOf(model,q)}</h3>
    <Reference k="identities" id={q.identity_id}/>
    <span>{q.why.join(' · ')}</span>
    <small>等待 {q.waiting_seconds} 秒 · {q.forecast_ms===null?'暂无工时预测':(q.forecast_ms/1000).toFixed(1)+' 秒预计工时'}</small>
    {q.blocked_by.map(i=><Reference key={i} k="tasks" id={i}>等待 {model.name('projects',model.find('tasks',i)?.data.project_id)} · {model.name('tasks',i)}</Reference>)}
    {q.depends_on.map(i=><Reference key={i} k="tasks" id={i}><Route size={14}/> 前置 · {model.name('tasks',i)}</Reference>)}
    {q.message_ids.map(i=><Reference key={i} k="messages" id={i}><MessagesSquare size={14}/> 交接消息 · {short(i)}</Reference>)}
    {q.delegation_ids.map(i=><Reference key={i} k="delegations" id={i}><GitFork size={14}/> 委派 · {short(i)}</Reference>)}
    {session.portfolio?.retrievals.filter(r=>r.task_ids.includes(id)).map(r=><Reference key={r.id} k="retrievals" id={r.id}>检索依据 · {r.current?'有效':'失效'}</Reference>)}
  </div>
}

export function SignalCard({row}:{row:Signal}){
  const {model,session}=useApp()
  const d=row.data
  const [selected,pick]=useState('')
  const ceo=model.directory.find(i=>i.data.coordinator)
  const link=model.find('connections',ceo?.data.primary_id)
  const turn=model.find('turns',d.turn_id)
  const eligible=d.subjects.every(s=>model.find('mandates',s.project_id)?.data.summary)
  const order=['conflict','verification'].includes(d.family)
  const first=selected||d.suggested_id||d.subjects[0]?.project_id
  const summary=d.subjects.map(s=>model.name('projects',s.project_id)).join(' / ')
  const disabled=session.state!=='ready'
  const canConsult=order&&d.state==='open'&&!turn&&eligible&&ceo&&link?.data.managed&&link.data.verified
  return <div className="stack pf-block">
    {d.identity_id&&<p>共享成员 <Reference k="identities" id={d.identity_id}/></p>}
    <small>规则发现 · 水位 #{d.watermark} · {date(d.at)}</small>
    {d.subjects.map(s=><div className="pf-option" key={s.project_id}>
      <Reference k="projects" id={s.project_id}/>
      <small>权重 {s.weight} · {s.pending} 项 · {s.held?'等待放行':'已放行'}</small>
      <small><Clock3 size={12}/> {date(s.until)}</small>
      {d.task_ids.filter(i=>model.find('tasks',i)?.data.project_id===s.project_id).map(i=><Reference key={i} k="tasks" id={i}/>)}
    </div>)}
    {order&&<p>本次只调整派工顺序，保留成员和权限。已启动的工作继续运行，其他项目按可用资源排队。</p>}
    {turn&&<Reference k="turns" id={turn.id}>CEO 咨询 · {label(turn.data.state)}</Reference>}
    {d.suggested_id&&<p className="pf-suggest">CEO 建议优先处理 {model.name('projects',d.suggested_id)}</p>}
    {order&&!turn&&d.state==='open'&&!canConsult&&<small>{!eligible?'需分别在项目责任中允许最小摘要。':'请先为 CEO 设置已探测的主模型。'}</small>}
    {canConsult&&!disabled&&<ActionForm compact submit={'请 CEO 建议 · 最多 '+price(link.data.ceiling_micro_usd!)}
      build={()=>({type:'signal.consult',expected_version:row.version,payload:{identity_id:ceo.id,signal_id:row.id,connection_id:link.id,
        connection_version:link.version,ceiling_micro_usd:link.data.ceiling_micro_usd!}})} onDone={()=>pick('')}>
      <small><ShieldCheck size={14}/> 本次经 {link.data.alias} 发出一份匿名摘要，只含阶段、接单渠道、数量、期限与权重。</small>
    </ActionForm>}
    {d.state==='open'&&!disabled&&<ActionForm compact submit={order?'拒绝改派，维持现状':'已核对，维持现状'}
      onDone={()=>pick('')} build={()=>({type:'signal.decide',expected_version:row.version,payload:{signal_id:row.id,action:'keep',first_id:null}})}>
      <small>原任务图和执行授权保持不变。</small></ActionForm>}
    {d.state==='kept'&&<p>已维持现状。{order?'仍可以单独批准新时序。':''}</p>}
    {order&&['open','kept'].includes(d.state)&&!disabled&&<ActionForm compact submit="批准新时序" onDone={()=>pick('')}
      build={()=>({type:'signal.decide',expected_version:row.version,payload:{signal_id:row.id,action:'order',first_id:first}})}>
      <Field name="优先项目"><select value={first} onChange={e=>pick(e.target.value)}>{d.subjects.map(s=>
        <option key={s.project_id} value={s.project_id}>{model.name('projects',s.project_id)} · {short(s.project_id)}</option>)}</select></Field>
      <small>同时放行 {summary}。各自仍受原费用、工具与期限限制。</small>
    </ActionForm>}
    {d.state==='applied'&&<p className="pf-suggest">时序已生效 · {model.name('projects',d.selected_id)} 优先</p>}
    {disabled&&<p className="notice">快照已陈旧，重新连接后才能处理。</p>}
  </div>
}
