import {useState} from 'react'
import {ArrowRight, Check, Network, Timer, UserRound} from 'lucide-react'
import type {ExecutionPolicy as Policy, IntakeDraft as Draft, WorkPlan} from './contract.generated'
import {Button,Field,Fields,useApp} from './ui'
import {date,localDate,short} from './model'
import {price} from './Connections'
import './work.css'

export const tools:Record<string,string>={
  compare:'分组差异',synthesis:'依据交接写说明',extract:'取原文摘录',memo:'撰写文稿',
  study:'论文表格复算',patch:'隔离补丁',inspect:'独立代码复查',
}
export const standards:Record<string,string>={
  compare:'分组差异逐行复算',synthesis:'说明与授权上游数值一致',extract:'原文摘录与来源一致',
  memo:'人工评阅文稿',study:'论文表格独立复算',patch:'隔离补丁通过回归',inspect:'独立复核补丁与测试',
}
type Edit={doc:Draft,patch:(change:Partial<Draft>)=>void}
const modes={balanced:'均衡',speed:'优先交付',economy:'优先控制费用'}
const fields=['记录编号','分组','原值','新值','单位']

// Display convenience only. The server parses strict CSV and rejects mismatches.
export function header(text=''){
  const line=text.replace(/^\uFEFF/,'').split(/\r?\n/)[0]
  const names=(line.match(/("(?:[^"]|"")*"|[^,]+)(?=,|$)/g)??[]).map(k=>k.replace(/^"|"$/g,'').replace(/""/g,'"'))
  return names.every(k=>k.length<=64)&&new Set(names).size===names.length?names:[]
}

function Spend({value,set}:{value:number,set:(n:number)=>void}){
  const [raw,update]=useState<string>()
  return <Field name="执行费用上限 · 美元" hint="按每次请求上界预留。余额与连接上限同时生效。">
    <input type="number" min="0.000001" max="99.999999" step="0.000001" aria-label="执行费用上限 · 美元"
      value={raw??String(value/1e6)} onChange={e=>{update(e.target.value);set(Math.floor(Number(e.target.value)*1e6))}}
      onBlur={()=>update(undefined)}/>
  </Field>
}

export function WorkPolicy({doc:d,patch}:Edit){
  const {model,session}=useApp()
  const account=model.all('model_accounts')[0]?.data
  const members=model.directory
  const connections=model.all('connections').filter(c=>c.data.enabled&&c.data.managed&&c.data.verified)
  const o=d.orchestration
  const [transition,ask]=useState<boolean>()
  const choose=(enabled:boolean)=>{
    if(enabled===!!o){ask(undefined);return}
    if(d.tasks.length){ask(enabled);return}
    toggle(enabled)
  }
  const names=header(d.material?.text??model.find('knowledge_versions',d.reference?.version_id)?.data.body??'')
  function toggle(enabled:boolean){
    ask(undefined)
    if(!!o===enabled)return
    if(!enabled){
      patch({orchestration:undefined,tasks:d.tasks.map(t=>({...t,assignee_id:null,method:tools[t.method]?'checklist':t.method}))})
      return
    }
    const expiry=Math.min(Date.now()+24*3600_000,...[account?.expires,d.valid_until].filter(Boolean).map(s=>Date.parse(s!)))
    patch({orchestration:{mode:'auto',objective:'balanced',max_calls:12,max_micro_usd:60_000,
        until:new Date(Math.floor(expiry/60000)*60000).toISOString(),retries:1,allow_backup:false,
        columns:names.length>=5?names.slice(0,5):[],pool:[]},
      limit:Math.max(d.limit,Math.max(4,d.tasks.length)*2),
      ...(d.target?{target:{...d.target,executor_id:null}}:{}),
      tasks:d.tasks.map(t=>({...t,method:tools[t.method]?t.method:'memo',assignee_id:null}))})
  }
  const set=(next:Partial<Policy>)=>o&&patch({orchestration:{...o,...next}})
  return <section className={'work-config'+(o?' enabled':'')} aria-label="执行安排">
    <div className="split"><h3>批准后如何执行</h3>
      <div className="plan-routes" role="group" aria-label="执行方式">
        <button type="button" aria-pressed={!o} onClick={()=>choose(false)}>本地工具</button>
        <button type="button" aria-pressed={!!o} onClick={()=>choose(true)}>AI 团队执行</button>
      </div>
    </div>
    {transition!==undefined&&<div className="plan-callout" role="group" aria-label="确认更换执行方式">
      <p>已有 {d.tasks.length} 项任务。切换后会清除原指派，{transition?'将本地方法改为需人工评阅的文稿。':'将模型方法改为本地清单并移除团队授权设置。'}目标、依赖与验收标准保留，请重新核对。</p>
      <div className="actions"><Button onClick={()=>ask(undefined)}>保留原设置</Button>
        <Button onClick={()=>toggle(transition)}>确认更换执行方式</Button></div>
    </div>}
    {!o?<small>本地模板不会调用模型。选择 AI 团队后，送审时可以核对分工、数据范围和费用。</small>:
      <>
        <p>负责人拟案后，由调度器匹配身份与工具。你确认分工和费用后自动启动，最终成果由你验收。</p>
        {(!account?.enabled||!connections.length)&&<p className="notice warning">请先在设置中确认模型账户、验证连接并为身份分配主模型。仍可保存草稿。</p>}
        {!!d.tasks.length&&d.tasks.some(t=>t.method==='memo')&&<small>请核对“标准与任务”中每项执行方法。文稿需要人工复核。</small>}
        <Fields>
          <Field name="人员安排"><select value={o.mode} onChange={e=>set({mode:e.target.value as Policy['mode'],delegate:false,spawn:false})}>
            <option value="auto">按任务匹配 · 可多人协作</option><option value="solo">全程一人</option>
          </select></Field>
          <Field name="调度目标"><select value={o.objective} onChange={e=>set({objective:e.target.value as Policy['objective']})}>
            {Object.entries(modes).map(([k,v])=><option key={k} value={k}>{v}</option>)}
          </select></Field>
          <Field name="模型请求上限" hint="含备用探测、失败及返工，不含拟案。"><input value={o.max_calls||''} type="number" min={1} max={192}
            onChange={e=>set({max_calls:Number(e.target.value)})}/></Field>
          <Spend value={o.max_micro_usd} set={max_micro_usd=>set({max_micro_usd})}/>
          <Field name="执行授权截止"><input aria-label="执行授权截止" type="datetime-local" value={localDate(o.until)}
            onChange={e=>{if(e.target.value)set({until:new Date(e.target.value).toISOString()})}}/></Field>
          <Field name="每项任务的返工上限" hint="自动重做和你退回修改共用次数。"><select value={o.retries} onChange={e=>set({retries:Number(e.target.value)})}>
            <option value="0">不重试</option><option value="1">最多再做一次</option></select></Field>
        </Fields>
        {names.length>=5&&<details open className="work-source">
          <summary>差异表口径 · 按列名核对</summary>
          <p>编号相同以最后一行修正为准。缺任一数值单列缺失，完整样本按组汇总新值减原值。质量换算为克，长度为米，时间为秒，金额为元，无量纲填 1。</p>
          <div className="work-columns">{fields.map((label,i)=><Field name={label} key={i}>
            <select aria-label={'差异表'+label} value={o.columns[i]??''} onChange={e=>{
              const cols=fields.map((_,j)=>o.columns[j]??names[j])
              const prior=cols.indexOf(e.target.value)
              if(prior>=0)cols[prior]=cols[i]
              cols[i]=e.target.value
              set({columns:cols})
            }}>
              <option value="" disabled>选择列名</option>{names.map(n=><option key={n}>{n}</option>)}
            </select></Field>)}</div>
        </details>}
        <details>
          <summary>候选成员 · {o.pool.length?'已选 '+o.pool.length+' 人':'所有可用身份'}</summary>
          <div className="work-members">{members.map(p=>{
            const checked=o.pool.includes(p.id)
            const primary=model.find('connections',p.data.primary_id)
            return <label className="check" key={p.id}><input type="checkbox" checked={checked}
                 onChange={()=>set({pool:checked?o.pool.filter(i=>i!==p.id):[...o.pool,p.id]})}/>
              <span><b>{p.data.name}</b><small>{p.data.role} · {primary?.data.alias??'未配置主模型'}</small></span>
            </label>
          })}</div>
          <Field name="无可用成员时的临时席位" hint="仅在无人可用时提议。随本批授权到期，单独列入审批。">
            <select value={o.temporary_connection_id??''} onChange={e=>set({temporary_connection_id:e.target.value||undefined})}>
              <option value="">保持阻塞</option>{connections.map(c=><option key={c.id} value={c.id}>{c.data.alias}</option>)}
            </select></Field>
        </details>
        <label className="check"><input type="checkbox" disabled={!!o.spawn} checked={o.allow_backup} onChange={e=>set({allow_backup:e.target.checked})}/>
          允许将备用模型列入方案，执行前重新探测并计费</label>
        {!d.target&&o.mode==='auto'&&<label className="check"><input type="checkbox" checked={!!o.delegate} onChange={e=>set({delegate:e.target.checked,spawn:false})}/>
          有限委派 · 一项计算或摘录交给另一成员，核验后恢复报告任务</label>}
        {!d.target&&o.mode==='auto'&&<label className="check">
          <input type="checkbox" checked={!!o.spawn} onChange={e=>set({spawn:e.target.checked,delegate:false,allow_backup:false})}/>
          允许指定成员自行创建一个临时子 Agent，或亲自执行。仅一项计算或摘录与一项说明，单层、共用额度，禁止转授。
        </label>}
        {!d.target?<details className="pf-config" open={!!(o.summary||o.hold||o.weight)}>
          <summary>跨项目调度与协调权限</summary>
          <Field name="按期交付权重" hint="1–100，同预算出现冲突时使用">
            <input type="number" min="1" max="100" value={o.weight??1} onChange={e=>set({weight:Number(e.target.value)})}/>
          </Field>
          <label className="check"><input type="checkbox" checked={!!o.hold} onChange={e=>set({hold:e.target.checked})}/>
            批准后暂缓派发，待我确认时序</label>
          <label className="check"><input type="checkbox" checked={!!o.summary} onChange={e=>set({summary:e.target.checked})}/>
            允许 CEO 在咨询时获得最小摘要。仅含匿名阶段、接单渠道、期限、权重及数量。</label>
        </details>:<Field name="可选检索快照" hint="仅用于指定接收人的同用途末端任务。证据正文随该项任务出域，最多 2 KiB。">
          <select value={o.retrieval_id??''} onChange={e=>set({retrieval_id:e.target.value||undefined})}>
            <option value="">不附加跨域证据</option>
            {model.all('retrievals').filter(r=>r.data.project_id===d.target?.project_id&&r.data.hits.length>0&&r.data.used_bytes<=2048&&
              session.portfolio?.retrievals.some(t=>t.id===r.id&&t.current)&&
              r.data.hits.every(h=>!h.disclosure_id||Date.parse(model.find('disclosures',h.disclosure_id)?.data.expires_at??'')>Date.now())).map(r=>
              <option key={r.id} value={r.id}>{model.name('identities',r.data.identity_id)} · {r.data.purpose} · {short(r.id)}</option>)}
          </select></Field>}
        <Research o={o} names={names} set={set}/>
        <small>如调整方式，请一并核对各任务的指派与执行方法。未决请求会保留占额，不会自动换人重试。</small>
      </>}
  </section>
}

function Research({o,names,set}:{o:Policy,names:string[],set:(p:Partial<Policy>)=>void}){
  const study=o.study
  const field=(key:'group'|'value')=><Field name={key==='group'?'分组列':'数值列'}>
    <select value={study?.[key]} onChange={e=>set({study:{...study!,[key]:e.target.value}})}>
      {names.map(n=><option key={n}>{n}</option>)}</select></Field>
  return <details open={!!study||!!o.engineering||undefined}>
    <summary>专项工具 · 论文表格或隔离代码</summary>
    <div className="plan-pane">
      <label className="check"><input type="checkbox" checked={!!study} disabled={!study&&names.length<2}
        onChange={e=>set({study:e.target.checked?{group:names[0],value:names[1],metric:'mean',dictionary:'',source:'',locator:'',table:'group,reference\n',tolerance:'0'}:undefined})}/>
        论文复现 · 选择至少两列的 CSV</label>
      {study&&<>
        <Fields>{field('group')}{field('value')}
          <Field name="复算统计量"><select value={study.metric} onChange={e=>set({study:{...study,metric:e.target.value as typeof study.metric}})}>
            {Object.entries({mean:'均值',sum:'合计',count:'样本数',min:'最小值',max:'最大值'}).map(([k,v])=><option key={k} value={k}>{v}</option>)}
          </select></Field>
          <Field name="表号或页码"><input value={study.locator} maxLength={180} onChange={e=>set({study:{...study,locator:e.target.value}})}/></Field>
        </Fields>
        <Field name="论文来源 · HTTPS" hint="只按引文记录，不会自动访问网址。"><input type="url" value={study.source} maxLength={400}
           onChange={e=>set({study:{...study,source:e.target.value}})}/></Field>
        <Field name="原表摘录" hint="保留首行 group,reference，随后每行填写一个组名和论文原值，用英文逗号分隔。原表与数据独立封存，计算成员看不到原值。">
          <textarea aria-label="原表摘录" rows={4} maxLength={1024} value={study.table}
            onChange={e=>set({study:{...study,table:e.target.value}})}/></Field>
        <Field name="绝对容差" hint="复算值保留六位小数。差异超出容差的行单独标明。">
          <input inputMode="decimal" maxLength={20} value={study.tolerance}
            onChange={e=>set({study:{...study,tolerance:e.target.value}})}/></Field>
        <Field name="数据字典和核对口径"><textarea rows={2} maxLength={450} value={study.dictionary}
           onChange={e=>set({study:{...study,dictionary:e.target.value}})}/></Field>
      </>}
      <label className="check"><input type="checkbox" checked={!!o.engineering} onChange={e=>set({
        engineering:e.target.checked?{case_id:'',digest:''}:undefined})}/>隔离补丁 · 仅限本机预登记的案例</label>
      {o.engineering&&<>
        <Field name="案例编号"><input value={o.engineering.case_id} onChange={e=>set({engineering:{...o.engineering!,case_id:e.target.value}})}/></Field>
        <Field name="案例摘要"><input value={o.engineering.digest} onChange={e=>set({engineering:{...o.engineering!,digest:e.target.value}})}/></Field>
      </>}
    </div>
  </details>
}

export function ManagedTemplates({doc:d,patch}:Edit){
  function template(...methods:string[]){
    patch({criteria:methods.map((m,i)=>({key:'C'+(i+1),text:standards[m]})),
      tasks:methods.map((method,i)=>({method,key:i?'B':'A',objective:(i?'依据上游成果写明结果和限制。':'')+d.goal.slice(0,350),
        covers:['C'+(i+1)],assignee_id:null,depends_on:i?['A']:[]}))})
  }
  return <div className="plan-callout">
    <h3>选择工作流程或自行编排</h3>
    <div className="actions">
      <Button onClick={()=>template('compare','synthesis')}>差异表与说明</Button>
      <Button onClick={()=>template('extract','synthesis')}>摘录与说明</Button>
      <Button onClick={()=>template('memo')}>撰写文稿</Button>
      {d.orchestration?.study&&<Button onClick={()=>template('study','synthesis')}>复现与报告</Button>}
      {d.orchestration?.engineering&&<Button onClick={()=>template('patch','inspect')}>补丁与复查</Button>}
    </div>
    <small>计算按登记规则独立复核。自定义要求及文稿须人工判断，最后由你验收整份成果。</small>
  </div>
}

export function Schedule({work,draft}:{work:WorkPlan,draft:Draft}){
  const {model,session}=useApp()
  const config=draft.orchestration!
  const inherited=model.find('mandates',draft.target?.project_id)?.data
  const reading=model.find("retrievals",config.retrieval_id)
  const canRead=reading&&session.state==='ready'&&session.portfolio?.retrievals.some(r=>r.id===reading.id&&r.current)&&
    reading.data.hits.every(h=>!h.disclosure_id||Date.parse(model.find('disclosures',h.disclosure_id)?.data.expires_at??'')>Date.now())
  const manual=draft.tasks.flatMap(t=>draft.criteria.filter(c=>t.covers.includes(c.key)&&
    (t.method==='memo'||c.text.trim()!==standards[t.method])).map(c=>t.key+' · '+c.text))
  return <section className="work-config enabled" aria-label="建议分工">
    <div className="split"><h3><Network/> 建议分工</h3><b>{work.calls} 次以内 · {price(work.micro)}</b></div>
    {!!manual.length&&<div className="plan-callout" aria-label="需要人工复核的标准" role="group">
      <b>这些标准需要人工复核</b>
      {manual.map((text,i)=><p key={i}>{text}</p>)}
      <small>执行后将等待指定评审人逐项确认，再交给你验收。</small>
    </div>}
    <div className="work-axis"><span>{modes[work.objective as keyof typeof modes]} · {work.optimal?'已证最优排程':'可行排程'}</span>
      <span><Timer/> 估计 {(work.makespan_ms/1000).toFixed(1)} 秒</span></div>
    {work.assignments.map(a=><article className="work-role" key={a.key}>
      <div className="split"><span className="work-person"><span className="work-node"><UserRound/></span>
        <strong>{a.name}</strong><small>{a.route==='primary'?'主':'备'} · {a.alias}</small></span>
        <code>{a.key} · {price(a.micro)}</code></div>
      <div className="work-track"><i style={{marginLeft:(100*a.start_ms/work.makespan_ms)+'%',width:(100*(a.end_ms-a.start_ms)/work.makespan_ms)+'%'}}/></div>
      <p>{tools[a.method]} <ArrowRight/> {a.model}</p>
      <small>{a.reason} · {a.eligible} 条候选路线 · {a.forecast==='observed'?'按近期耗时':'按初始估计'}</small>
      <small>首轮费用估计 {price(a.estimated_micro)} · {a.cost_basis==='observed'?'依据本连接同类用量':'按工具典型用量与登记单价估算'}</small>
      <small>授权工具 {a.tool} · {a.calls} 次以内 · {a.handoffs.length?'接收 '+a.handoffs.join('、')+' 的核验成果':'无交接输入'}</small>
      {['compare','study'].includes(a.method)&&<small>本机只读 MCP · 仅解析本次选中的表格快照</small>}
      {['patch','inspect'].includes(a.method)&&<small>{a.method==='patch'?'Codex · 生成隔离补丁':'Claude Code · 独立复查'} · 限本机受控网关</small>}
      <details><summary>身份和费率版本</summary><p>{a.role}</p>
        <code>{a.identity_id?short(a.identity_id)+' v'+a.identity_version:'批准时创建临时成员'} · {short(a.connection_id)} v{a.connection_version} · {a.price_revision}</code></details>
    </article>)}
    <small>调度估计仅涵盖执行和交接，排队、人审和返工另计。最优性只针对所用估计与有限候选范围。</small>
    <div><b>出域范围</b><p>向列出的模型发送本项任务目标、工具参数、工具结果、返工意见和列明的上游摘要。文稿与摘录最多引用前 600 个字符。代码案例包括获批的源文件与公开测试。不会发送其他私聊或密钥。</p></div>
    {config.study&&<details><summary>论文口径 · {config.study.locator} · 容差 {config.study.tolerance}</summary>
      <p>{config.study.source} · {config.study.dictionary}</p><pre>{config.study.table}</pre>
      <small>本地核对已封存的引文摘录与版本，不联网复核网页。原值、差值和引用将随已核验的成果发给报告成员。</small></details>}
    {config.spawn&&<p>允许父 Agent 自主选择一次临时派生或亲自执行。仅限上列任务、主模型与指定工具，共用同一执行席位和费用上限。子 Agent 不可再派生，核验后恢复父任务。</p>}
    {inherited?<p>沿用项目责任 · {inherited.hold?'等待你放行':'按授权调度'} · 权重 {inherited.weight} · {inherited.summary?'允许最小摘要':'不共享摘要'}</p>:
      config.hold&&<p>批准后仍需你在首页放行。</p>}
    {config.weight&&<p>项目权重 {config.weight}</p>}
    {config.summary&&<p>允许协调者获取匿名阶段、接单渠道、期限、权重与待办数量。每次模型咨询仍需单独确认。</p>}
    {reading&&<details open><summary>随任务出域的证据 · {reading.data.used_bytes} B</summary>
      <small>{reading.data.purpose} · {model.name('identities',reading.data.identity_id)} · {reading.data.sha256}</small>
      {!canRead?<p>授权已失效或快照需要重新核对。请重新检索。</p>:reading.data.hits.map(h=><div key={h.facet_id}>v{h.revision} · {model.name('facets',h.facet_id)}
        <pre>{model.find('knowledge_versions',h.version_id)?.data.body}</pre></div>)}
    </details>}
    {config.delegate&&<span className="work-person"><Check/> 一次委派，子任务核验通过后只恢复一次</span>}
    <small>每项最多返工 {config.retries} 次，自动重做和手动退回共用 · 授权截止 {date(work.until)}</small>
    {!!work.excluded.length&&<details><summary>不可用的路线 · {work.excluded.length}</summary>
      {work.excluded.map((a,i)=><p key={i}>{a.name} · {a.route==='primary'?'主':'备'} · {a.reason}</p>)}</details>}
  </section>
}
