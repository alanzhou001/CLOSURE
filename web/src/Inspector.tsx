import { useEffect, useRef } from 'react'
import { ContinueChat } from './Chat'
import { ConnectionDetail, Receipt } from './Connections'
import { Launch, IntakeBoard } from './Intakes'
import { PersonDetail, MemberLink, SpaceContact } from './Directory'
import { ArrowLeft, ExternalLink, Pause, Play, X } from 'lucide-react'
import type { Resource } from './contract.generated'
import { Button, Entries, Entry, Info, Pill, useApp } from './ui'
import { artifactEvidence, date, label, names, resourceState, scopeLabels, short, title } from './model'
import { AgentForm, Budget, Capability, Grant, Member, MessageForm, MissionForm, Named, Rename, StateButtons, Steward, WithReason } from './forms'
import { Approval, ApprovalSummary, Charge, KnowledgeActions, ReadEvidence, Reconcile, Review } from './evidence'

import {IndexAction,ReuseDetail,SkillAction} from './Reuse'
import {SignalCard,ProjectPortfolio,TaskQueue,Role,MandateHistory} from './Portfolio'
function Details({row:r}:{row:Resource}) {
  const {model:m,open,focus,go,inspect}=useApp()
  const list=(items:Resource[],heading:string)=>items.length?<div><h3>{heading}</h3><Entries items={items}/></div>:null
  const link=(kind:Resource['kind'],id?:string|null)=>{
    const item=m.find(kind,id)
    return item?<button className="link" type="button" onClick={()=>inspect(item)}>{title(item)} <ExternalLink/></button>:short(id)
  }
  switch(r.kind) {
    case 'conversations':return <>
      <Info rows={[[ '接收人',link('identities',r.data.identity_id)],['材料范围','本会话'],['会话轮数',r.data.turn_count],['创建时间',date(r.data.created_at)]]}/>
      <ContinueChat thread={r}/>
    </>
    case 'connections':return <ConnectionDetail connection={r}/>
    case 'turns':return <><Receipt turn={r}/>{r.data.intake_id&&<Launch text="查看关联委托" initial={{id:r.data.intake_id}}/>}</>
    case 'model_accounts':return <Button onClick={()=>go('设置')}>管理模型额度</Button>
    case 'intakes':case 'proposals':case 'applications':return <Launch text="查看委托与方案" initial={{id:r.kind==='intakes'?r.id:r.data.intake_id}}/>
    case 'identities':return <PersonDetail person={r}/>
    case 'facets':case 'disclosures':case 'retrievals':case 'recipes':case 'licenses':case 'invocations':return <ReuseDetail row={r}/>
    case 'signals':return <SignalCard row={r}/>
    case 'mandates':return <MandateHistory row={r}/>
    case 'participations':return <><Role row={r}/><Info rows={[['长期身份',link('identities',r.data.identity_id)],['执行身份',link('agents',r.data.agent_id)],['所属项目',link('projects',r.data.project_id)]]}/></>
    case 'spaces':return <>
      {m.control?.data.m4&&<><SpaceContact space={r}/><IntakeBoard space={r.id}/></>}
      <Info rows={[[m.control?.data.m4?'项目内负责人':'负责人',link('agents',r.data.steward_id)]]}/>
      <div className="actions">
        <Button disabled={r.data.state!=='active'} onClick={()=>open('新建目标',<MissionForm space={r.id}/>)}>新建目标</Button>
        <Button disabled={r.data.state!=='active'} onClick={()=>open('设置负责人',<Steward row={r}/>)}>设置负责人</Button>
        <StateButtons row={r}/>
      </div>
      {list(m.all('missions').filter(x=>x.data.space_id===r.id),'空间目标')}
    </>
    case 'missions':return <>
      <Info rows={[['空间',link('spaces',r.data.space_id)],['标准版本',r.data.criteria_version],['截止',date(r.data.deadline)]]}/>
      {r.data.acceptance.map(c=><div key={c.key} className="subform">
        <div className="split"><strong>{c.text}</strong>{r.data.accepted_keys.includes(c.key)?<Pill state="pass"/>:
          <Pill state="pending">{r.data.unmapped_keys.includes(c.key)?'待映射':'未验收'}</Pill>}</div>
        {r.data.obligations.filter(o=>o.criterion_key===c.key).map(o=><span key={o.project_id}>
          {m.name('projects',o.project_id)} · {o.status==='mapped'?'已映射':o.status==='released'?'已退回':'待映射'}</span>)}
      </div>)}
      <div className="actions"><Button onClick={()=>open('修订目标与标准',<MissionForm mission={r}/>)}>修订标准</Button>
        <Button onClick={()=>open('追加项目',<Named kind="project" parent={r.id}/>)}>追加项目</Button>
        <StateButtons row={r}/></div>
      {list(m.all('projects').filter(x=>x.data.mission_id===r.id),'责任项目')}
    </>
    case 'projects':return <>
      <ProjectPortfolio pid={r.id}/>
      {m.all('applications').filter(a=>a.data.project_id===r.id).map(a=>
        <Launch key={a.id} text="查看建项回执" initial={{id:a.data.intake_id}}/>)}
      <Info rows={[['目标',link('missions',r.data.mission_id)],['任务图',r.data.graph_revision],['知识代次',r.data.knowledge_epoch],
        ['无进展轮数',r.data.no_progress_count],['停止原因',r.data.stop_reason]]}/>
      <div className="actions"><Button onClick={()=>{focus(r.id);go('空间')}}>进入项目</Button>
        <Button onClick={()=>open('编辑项目',<Rename project={r}/>)}>重命名</Button><StateButtons row={r}/></div>
    </>
    case 'teams':return <>
      <Info rows={[['所属项目',link('projects',r.data.project_id)],['负责人',link('agents',r.data.steward_id)]]}/>
      <div className="actions">
        <Button disabled={r.data.state!=='active'} onClick={()=>open('添加成员',<Member row={r}/>)}>添加成员</Button>
        <Button disabled={r.data.state!=='active'} onClick={()=>open('设置负责人',<Steward row={r}/>)}>设置负责人</Button>
        <StateButtons row={r}/>
      </div>
      {r.data.members.map((x,i)=><div key={i} className="subform">
        <div>{link('agents',x.agent_id)} · {x.role}</div>
        <small>{date(x.joined_at)} 加入 {x.left_at?date(x.left_at)+' 离开':''}</small>
        {!x.left_at&&<Button onClick={()=>open('移出成员',<Member row={r} agentId={x.agent_id}/>)}>移出成员</Button>}
      </div>)}
    </>
    case 'agents': {
      const spec=m.find('agent_specs',r.data.current_spec_id)
      return <>
        {m.control?.data.m4&&<MemberLink agent={r}/>}
        <Info rows={[['所属项目',link('projects',r.data.home_project_id)],['父身份',link('agents',r.data.parent_id)],
          ['深度',r.data.depth],['到期',date(r.data.expires_at)],['当前规格',link('agent_specs',r.data.current_spec_id)],
          ['角色',spec?.data.spec.role],['占用',r.data.busy?'工作中':'空闲'],
          ['模型',spec?.data.spec.model_id?link('capabilities',spec.data.spec.model_id):'不使用模型'],
          ['并发上限',spec?.data.spec.limits.max_concurrency],['子身份上限',spec?.data.spec.limits.can_spawn?spec.data.spec.limits.max_children:0],
          ['运行时',link('capabilities',spec?.data.spec.runtime_id)],['策略',link('capabilities',spec?.data.spec.policy_id)]]}/>
        <div className="actions">
          {r.data.state!=='archived'&&<>
            <Button onClick={()=>open('修订智能体',<AgentForm row={r}/>,true)}>修订规格</Button>
            <Button onClick={()=>open('授予权限',<Grant agent={r.id}/>)}>添加授权</Button>
          </>}
          <StateButtons row={r}/>
        </div>
        {list(m.all('grants').filter(x=>x.data.principal_id===r.id),'权限记录')}
        {list(m.all('agent_specs').filter(x=>x.data.agent_id===r.id),'规格历史')}
        {list(m.all('agents').filter(x=>x.data.parent_id===r.id),'派生身份')}
        {list(m.all('runs').filter(x=>x.data.agent_id===r.id),'执行记录')}
      </>
    }
    case 'templates':case 'agent_specs':return <>
      <Info rows={[['职责',r.data.spec.objective],['运行时',link('capabilities',r.data.spec.runtime_id)],
        ['策略',link('capabilities',r.data.spec.policy_id)],['说明',r.data.spec.instructions],
        ['执行次数上限',r.data.spec.limits.max_attempts],['并发上限',r.data.spec.limits.max_concurrency]]}/>
      <Button onClick={()=>open('从规格创建',<AgentForm seed={r.data.spec}/>,true)}>从此版创建身份</Button>
    </>
    case 'tasks': {
      const runs=m.all('runs').filter(x=>x.data.task_id===r.id)
      const reviews=m.all('reviews').filter(x=>x.data.request.task_id===r.id)
      const active=!['succeeded','failed','cancelled'].includes(r.data.state)
      return <>
        <TaskQueue id={r.id}/>
        <SkillAction task={r}/>
        <Info rows={[['项目',link('projects',r.data.project_id)],['执行者',link('agents',r.data.assigned_agent_id)],
          ['优先级',r.data.priority],['截止',date(r.data.deadline)],['执行轮数',r.data.execution_rounds],
          ['尝试次数',r.data.attempts],['阻塞原因',r.data.blocked_reason],['验收标准',r.data.criteria.join(' · ')],
          ['指定模型',r.data.model_override_id?link('capabilities',r.data.model_override_id):'沿用智能体规格'],
          ['原任务',link('tasks',r.data.supersedes_id)],['决策',link('decisions',r.data.decision_id)]]}/>
        {active&&<div className="actions">{(['block','retry','cancel'] as const).filter(a=>a==='cancel'||(a==='retry'?r.data.state==='blocked':r.data.state!=='blocked')).map(a=>{
          const verb={block:'阻塞任务',retry:'重试',cancel:'取消任务'}[a]
          return <Button key={a} onClick={()=>open(verb,<WithReason verb={verb} build={reason=>({
            type:'task.control',expected_version:r.version,payload:{task_id:r.id,action:a,reason},
          })}/>)}>{verb}</Button>
        })}</div>}
        {r.data.required_inputs.map(i=><div key={i.id}>固定输入 · {link(i.kind==='artifact'?'artifacts':'knowledge_versions',i.id)} v{i.version}</div>)}
        {!reviews.length&&<small>暂无独立核验记录，证据覆盖尚未知。</small>}
        {list(runs.reverse(),'执行尝试')}
        {list(reviews.reverse(),'独立评审')}
        {list(m.all('decisions').filter(x=>x.data.task_id===r.id).reverse(),'选择历史')}
      </>
    }
    case 'runs':return <>
      <Info rows={[['任务',link('tasks',r.data.task_id)],['段类型',label(r.data.segment_kind)],['执行轮',r.data.execution_round_id],
        ['租约截止',date(r.data.lease_until)],['防护序号',r.data.fence],['执行器',link('workers',r.data.worker_id)],
        ['停止请求',r.data.stop_requested?'等待确认':'无'],['实际运行时',link('capabilities',r.data.runtime_id)],
        ['实际模型',r.data.model_id?link('capabilities',r.data.model_id):'未使用模型'],
        ['作者',link('agents',r.data.agent_id)],['当时规格',link('agent_specs',r.data.spec_id)],['决策',link('decisions',r.data.decision_id)],
        ['快照',link('snapshots',r.data.snapshot_id)],['核对单',link('reconciliations',r.data.case_id)],['失败原因',r.data.error_code],
        ['用量',r.data.usage.map(u=>`${u.amount??'未知'} ${u.unit}`).join(' · ')||'未报告'] ]}/>
      {list(m.all('artifacts').filter(x=>x.data.run_id===r.id),'产物')}
      {list(m.all('reviews').filter(x=>x.data.request.target_run_id===r.id),'评审')}
      {list(m.all('reservations').filter(x=>x.data.run_id===r.id),'预留明细')}
    </>
    case 'decisions':return <>
      <Info rows={[['任务',link('tasks',r.data.task_id)],['图版本',r.data.graph_revision],['选择理由',r.data.reason],
        ['选中',link('agents',r.data.chosen?.agent_id)],['费用上限',r.data.estimate.map(x=>x.amount+' '+x.unit).join(' · ')||'未选择']]}/>
      <h3>候选与排除</h3>
      {r.data.candidates.map((c,i)=><div key={i} className="subform">
        {link('agents',c.agent_id)}
        <small>优先级 {c.priority} · 等待 +{c.wait_bonus} · 临期 +{c.deadline_bonus} · 得分 {c.score}</small>
        <p>{c.exclusion_reasons.join(' · ') || '可选'}</p>
      </div>)}
    </>
    case 'reviews':return <>
      <Info rows={[['任务',link('tasks',r.data.request.task_id)],['执行',link('runs',r.data.request.target_run_id)],
        ['核验者',r.data.reviewer_kind==='human'?'人工':'独立检查器'],['结论依据',r.data.reason],
        ['检查覆盖',`${r.data.checks.length} / ${r.data.request.required_checks.length}`],
        ['快照',link('snapshots',r.data.request.snapshot_id)],['证据清单',r.data.request.manifest_hash]]}/>
      {r.data.status==='pending'&&r.data.reviewer_kind==='human'&&<Button tone="primary" onClick={()=>open('逐项评审',<Review row={r}/>,true)}>核验证据</Button>}
      {r.data.request.required_checks.map(c=><div className="subform" key={c.key}>
        <strong>{c.text}</strong><small>{c.key}</small>
        {r.data.checks.find(x=>x.key===c.key)?.evidence.map(e=><span key={e.id}>{e.kind==='artifact'?link('artifacts',e.id):e.kind==='knowledge_version'?link('knowledge_versions',e.id):short(e.id)} · v{e.version}</span>)}
      </div>)}
    </>
    case 'snapshots':return <>
      <Info rows={[['图版本',r.data.graph_revision],['标准版本',r.data.criteria_version],['覆盖',label(r.data.coverage)],
        ['时效',r.data.stale?'已失效':'未标为失效'],['内容摘要',r.data.manifest_hash]]}/>
      {r.data.refs.map(i=><div key={i.id}>{link(i.kind==='artifact'?'artifacts':'knowledge_versions',i.id)} · v{i.version}</div>)}
    </>
    case 'knowledge':return <>
      <Button onClick={()=>open('提议新版本',<KnowledgeImport item={r}/>)}>提议新版本</Button>
      {list(m.all('knowledge_versions').filter(x=>x.data.item_id===r.id),'修订历史')}
    </>
    case 'knowledge_versions':return <>
      <Info rows={[['版本',r.data.revision],['知识条目',link('knowledge',r.data.item_id)],['作者',short(r.data.author_id)],['摘要',r.data.sha256]]}/>
      <pre>{r.data.body??'无权读取正文'}</pre>
      <IndexAction v={r}/><KnowledgeActions row={r}/>
      {r.data.provenance.map(p=>{const item=m.resolve(p);return item&&<Entry key={p.id} item={item}/>})}
    </>
    case 'messages':return <>
      <p className="body-text">{r.data.body}</p>
      <Info rows={[['发送时间',date(r.data.created_at)],['发送者',m.find('agents',r.data.sender_id)?link('agents',r.data.sender_id):'项目所有者'],['收件范围',r.data.channel??link('agents',r.data.recipient_id)]]}/>
      {r.data.refs.map(p=>{const item=m.resolve(p);return item&&<Entry key={p.id} item={item}/>})}
      <Button onClick={()=>open('回复',<MessageForm reply={r}/>)}>回复</Button>
    </>
    case 'artifacts':return <>
      <Info rows={[['所属项目',link('projects',r.data.project_id)],['执行来源',link('runs',r.data.run_id)],['可用性',r.data.available?'可读取':'不可用']]}/>
      {r.data.available&&<ReadEvidence evidence={artifactEvidence(r)}/>}
      {list(r.data.provenance.flatMap(i=>m.resolve(i)??[]),'材料来源')}
    </>
    case 'approvals':return <>
      <ApprovalSummary row={r}/>
      {r.data.status==='pending'&&r.data.mode==='simulated'&&<div className="actions">
        <Button tone="primary" disabled={Date.parse(r.data.object.expires_at)<=Date.now()} onClick={()=>open('审批动作',<Approval row={r} approve/>)}>核对并批准</Button>
        <Button onClick={()=>open('拒绝动作',<Approval row={r} approve={false}/>)}>拒绝</Button>
      </div>}
      {r.data.status==='approved'&&<Button onClick={()=>open('撤销批准',<WithReason verb="撤销批准" build={reason=>({
        type:'approval.revoke',expected_version:r.version,payload:{approval_id:r.id,reason},
      })}/>)}>撤销批准</Button>}
    </>
    case 'reconciliations':return <>
      <Info rows={[['派发执行',link('runs',r.data.run_id)],['未核清',r.data.unresolved]]}/>
      {r.data.unresolved>0&&<p>接收方的执行结果尚未核清。请查明回执后再逐项处理。</p>}
      {r.data.items.map(x=><div key={x.id} className="subform"><Pill state={x.state}/><small>{x.id}</small>{link('approvals',x.approval_id)}
        <small>{x.provider_ref?'接收记录 · '+x.provider_ref:'暂未取得接收方记录'}</small>
        {x.evidence.map(e=><span key={e.id} className="mono">{e.kind} · v{e.version} · {e.sha256}</span>)}
      </div>)}
      <Button tone="primary" onClick={()=>open('逐项核对',<Reconcile row={r}/>)}>逐项核对</Button>
    </>
    case 'effects':return <>
      <Info rows={[['意图',r.data.intent_id],['审批',link('approvals',r.data.status.approval_id)],['核对单',link('reconciliations',r.data.case_id)]]}/>
      {r.data.attempts.map(a=><div key={a.id} className="split"><Pill state={a.state}/>{link('runs',a.run_id)}</div>)}
    </>
    case 'budgets':return <>
      <Info rows={[['账户类型',r.data.mode==='live'?'真实':'模拟'],['适用范围',scopeLabels[r.data.scope.kind]+' · '+short(r.data.scope.id)],['上级账户',link('budgets',r.data.parent_id)],
        ['上限',r.data.limit_amount],['已结算',r.data.settled],['预留',r.data.reserved],['其中未结',r.data.unsettled],
        ['子级未占用',r.data.earmarked],['超额',r.data.excess],['冻结',r.data.frozen?'是':'否']]}/>
      {r.data.mode==='live'?<small>真实账户由本机策略管理。</small>:<Button onClick={()=>open('调整预算',<Budget row={r}/>)}>调整预算</Button>}
      {list(m.all('reservations').filter(x=>x.data.account_id===r.id),'预留与结算')}
    </>
    case 'reservations':return <>
      <Info rows={[['账户',link('budgets',r.data.account_id)],['执行',link('runs',r.data.run_id)],['预留',r.data.amount],['实耗',r.data.actual]]}/>
      {r.data.state==='unknown'&&<p>费用凭据暂不完整，已保留占额。核对账单后再结算。</p>}
      {r.data.details.map(d=><div className="subform" key={d.id}>
        <Pill state={d.state}/><small>调用 {d.charge_id}</small><p>上界 {d.amount} · 实耗 {d.actual??'未知'}</p>
        <Button onClick={()=>open('处理费用',<Charge row={r} detail={d.id}/>)}>处理费用</Button>
      </div>)}
    </>
    case 'workers':return <>
      <Info rows={[['身份',r.data.trust_class],['最近心跳',date(r.data.last_seen)],['有效期',date(r.data.expires_at)],
        ['运行时',r.data.runtime_ids.map(id=>m.name('capabilities',id)).join(' · ')]]}/>
      {r.data.enabled&&<Button onClick={()=>open('撤销执行器',<WithReason verb="撤销" build={reason=>({
        type:'worker.revoke',expected_version:r.version,payload:{worker_id:r.id,reason},
      })}/>)}>撤销执行器</Button>}
    </>
    case 'grants':return <>
      <Info rows={[['身份',link('agents',r.data.principal_id)],['能力',link('capabilities',r.data.capability_id)],['操作',r.data.actions.join(' · ')],
        ['有效期',date(r.data.expires_at)],['撤销时间',date(r.data.revoked_at)]]}/>
      {!r.data.revoked_at&&<div className="actions">
        {m.find('capabilities',r.data.capability_id)?.data.mode!=='live'&&
          <Button onClick={()=>open('修改授权',<Grant row={r}/>)}>修改授权</Button>}
        <Button onClick={()=>open('撤销授权',<WithReason verb="撤销授权" build={reason=>({
          type:'grant.configure',expected_version:r.version,payload:{action:'revoke',grant_id:r.id,reason},
        })}/>)}>撤销授权</Button>
      </div>}
    </>
    case 'capabilities':return <>
      <Info rows={[['类别',r.data.kind],['模式',r.data.mode==='live'?'真实接入':'模拟'],
        [r.data.mode==='live'?'上次探测':'探测',!r.data.enabled?'已禁用':r.data.probe?.available?'可用':r.data.probe?.reason??'未探测'],['修订',r.data.revision]]}/>
      {r.data.mode==='live'?<>
        {r.data.probe&&<Info rows={[
          ['探测时间',date(r.data.probe.probed_at)],['探测修订',r.data.probe.revision],
          ['结构化输出',r.data.probe.structured_output?'支持':'不支持'],
          ['工具调用',r.data.probe.tool_calls?'支持':'不支持'],
          ['取消',r.data.probe.can_cancel?'支持':'不支持'],['续用',r.data.probe.can_resume?'支持':'不支持'],
          ['用量单位',r.data.probe.usage_units.join(' · ')||'未知'],
        ]}/>}
        <small>此处只读。当前接入状态见设置中的「接入与试点」。</small>
      </>:<Button onClick={()=>open('配置模拟能力',<Capability row={r}/>)}>配置能力</Button>}
    </>
    case 'delegations':return <Info rows={[['执行方式',r.data.choice?{spawn:'临时创建子 Agent',reuse:'委派给成员',self:'自行执行'}[r.data.choice]:'任务委派'],['父身份',link('agents',r.data.principal_id)],['执行身份',link('agents',r.data.executor_id)],['授权截止',date(r.data.expires_at)],['父任务',link('tasks',r.data.parent_task_id)],['子任务',link('tasks',r.data.child_task_id)],['后继',link('tasks',r.data.resume_task_id)]]}/>
    case 'system':return <Info rows={[['状态',r.data.paused?<Pause/>:<Play/>],['原因',r.data.reason],['执行代次',r.data.execution_epoch]]}/>
    default:return null
  }
}

import {ImportFile as KnowledgeImport} from './evidence'
export function Inspector({row,back}:{row:Resource,back?:()=>void}) {
  const {inspect,session,model}=useApp()
  const panel=useRef<HTMLElement>(null)
  useEffect(()=>{
    if(!model.control?.data.m4)return
    const source=document.activeElement
    panel.current?.focus()
    return ()=>{if(source instanceof HTMLElement&&source.isConnected)source.focus({preventScroll:true})}
  },[model.control?.data.m4])
  const events=session.events.filter(e=>e.subject.id===row.id || e.payload.refs.some(r=>r.id===row.id))
  return <aside ref={panel} tabIndex={-1} className="inspector" aria-label="详情">
    <div className="split">
      {back&&<Button tone="icon" aria-label="返回上个详情" onClick={back}><ArrowLeft/></Button>}
      <div className="eyebrow">{names[row.kind]} / v{row.version}</div>
      <Button tone="icon" onClick={()=>inspect()} aria-label="关闭详情"><X/></Button>
    </div>
    <div className="stack" key={row.kind+row.id}>
      <div><h2>{row.kind==='identities'?model.name(row.kind,row.id):title(row)}</h2>{row.kind!=='approvals'&&<Pill state={resourceState(row)}/>}</div>
      <Details row={row}/>
      {events.length>0&&<details><summary>最近事件 · {events.length}</summary>
        {events.map(e=><p key={e.event_id}>#{e.seq} · {e.type} · {date(e.ts)}</p>)}</details>}
      <details><summary>原始读模型</summary><pre>{JSON.stringify(row,null,2)}</pre></details>
      <small className="mono">{row.id}</small>
    </div>
  </aside>
}
