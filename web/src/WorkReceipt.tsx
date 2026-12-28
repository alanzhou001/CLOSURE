import {useState} from 'react'
import {ArrowRight,Check,Download,RefreshCw,RotateCcw,Square} from 'lucide-react'
import type {View,WorkRecord,DeliveryDecision} from './contract.generated'
import type {useIntake} from './useIntake'
import {Button,Field,Info,Pill} from './ui'
import {date,label,short} from './model'
import {price} from './Connections'
import {ReadEvidence} from './evidence'
import {Schedule,tools} from './WorkPolicy'

type Editor=ReturnType<typeof useIntake>
type Task=WorkRecord['tasks'][number]
type Action=DeliveryDecision['action']
type Source={proof:string,value:string,method:string,selection?:{selected:boolean,key:string,reason:string},data?:{references?:Source[]}}
const citesStudy=(ref:Source):boolean=>ref.method==='study'||!!ref.data?.references?.some(citesStudy)
type Proof={value:string,finding:string,receipt:string,signals?:string[],evidence:{
  rows?:{group:string,n:number,missing?:number,delta?:string,unit?:string,estimate?:string}[],
  duplicates?:number,corrections?:number,script?:string,source?:string,locator?:string,dictionary?:string,
  comparison?:{group:string,reference:string,delta:string,reproduced:boolean}[],citation?:string,tolerance?:string,
  excerpt?:string,diff?:string,tests?:unknown,verdict?:string,
  references?:Source[]
}}
export const stateNames:Record<WorkRecord['state'],string>={
  executing:'协作中',submitted:'待你验收',stale:'证据已失效',accepted:'已验收',stopped:'已停止',blocked:'需要处理',
}
const titles={accept:'验收成果',return:'退回返工',stop:'停止执行'}
const reasons:Record<string,string>={SCOPE_DENIED:'权限或身份已变更',BUDGET_EXCEEDED:'可用额度不足',
  SNAPSHOT_STALE:'材料已失效',ATTEMPT_LIMIT:'达到次数上限',NO_CANDIDATE:'没有匹配的执行人',RUN_FAILED:'执行失败或回执未明',
  DEADLINE_EXPIRED:'执行授权已过期',NO_PROGRESS:'达到返工上限',INVALID_INPUT:'输入或模型格式不符',CHILD_BLOCKED:'子任务受阻'}
const millis=(n:number)=>n<1000?n+' ms':(n/1000).toFixed(1)+' s'
function download(name:string,text:string){
  const uri=URL.createObjectURL(new Blob([text],{type:'text/plain;charset=utf-8'}))
  const a=document.createElement('a')
  a.href=uri;a.download=name;a.click()
  window.setTimeout(()=>URL.revokeObjectURL(uri),3000)
}
const observations:Record<string,string>={
  'up/full':'上升，配对完整','up/gap':'上升，有缺失',
  'down/full':'下降，配对完整','down/gap':'下降，有缺失',
  'flat/full':'无变化，配对完整','flat/gap':'无变化，有缺失',
  empty:'无完整配对，无法计算',
}
function Deliverable({task}:{task:Task}){
  if(!task.output)return null
  let result:Proof
  try{result=JSON.parse(task.output) as Proof}catch{return <small>成果格式不可读，请核对原文件。</small>}
  const data=result.evidence
  if(!data)return null
  const research=task.method==='study'||data.references?.some(citesStudy)
  return <>
    {!task.current&&<strong>历史或待审候选 · 尚无当前通过证明</strong>}
    {data.rows&&<div className="work-table"><table><thead>
      <tr><th>分组</th><th>样本数</th>{task.method==='compare'?<><th>缺失</th><th>差值</th><th>单位</th></>:<th>复算值</th>}</tr></thead>
      <tbody>{data.rows.map(r=><tr key={r.group}><td>{r.group}</td><td>{r.n}</td>
        {task.method==='compare'?<><td>{r.missing}</td><td>{r.delta}</td><td>{r.unit}</td></>:<td>{r.estimate}</td>}</tr>)}</tbody></table></div>}
    {data.duplicates!==undefined&&<small>重复 {data.duplicates} 行 · 修正 {data.corrections} 行 · 按最新编号版本计算</small>}
    {data.locator&&<p>{data.source} · {data.locator}<br/>{data.dictionary}</p>}
    {data.comparison&&<div className="work-table">
      <b>原文与复算 · 绝对容差 {data.tolerance}</b>
      <table><thead><tr><th>分组</th><th>原文</th><th>复算减原文</th><th>核对</th></tr></thead>
        <tbody>{data.comparison.map(r=><tr key={r.group}><td>{r.group}</td><td>{r.reference}</td><td>{r.delta}</td>
          <td className={r.reproduced?'':'mismatch'}>{r.reproduced?'一致':'超出容差'}</td></tr>)}</tbody></table>
      <small>引文摘录摘要 · {data.citation}</small>
    </div>}
    {data.script&&<Button onClick={()=>download('reproduce.py',data.script!)}><Download/>下载复算脚本</Button>}
    {data.excerpt&&<blockquote>{data.excerpt}</blockquote>}
    {data.references?.map(r=><small key={r.proof}>上游回执 {r.proof} · 引用值 {r.value}
      {r.selection&&' · '+r.selection.key+' '+(r.selection.selected?'采用':'保留')+' · '+r.selection.reason}</small>)}
    {data.diff&&<details open><summary>隔离补丁</summary><pre>{data.diff}</pre></details>}
    {data.tests!==undefined&&<details><summary>回归证据</summary><pre>{JSON.stringify(data.tests,null,2)}</pre></details>}
    {data.verdict&&<b>{{approve:'独立复查通过',candidate:'隔离候选',reject:'独立复查未通过'}[data.verdict]??data.verdict}</b>}
    {task.current&&data.rows&&result.signals&&<div className="work-observations">
      {data.rows.map((v,i)=><span key={v.group}>{v.group} 组 · {observations[result.signals![i]]}</span>)}
    </div>}
    {!!task.figures.length&&<div><b>说明所据数值 · 来自本次核验行</b>
      {task.figures.map((v,i)=><p key={i}>{v}{result.signals?.[i]&&' · '+observations[result.signals[i]]}</p>)}</div>}
    {research?<details><summary>模型原始说明 · 文字未核验</summary>
      <small>仅用于核对原始回执。请以数据字典和复算行判断指标名称与数值。原始说明未纳入签收结论。</small>
      <p>{result.finding}</p><small>回执 {result.receipt} · 引用值 {result.value}</small>
    </details>:<div><small>成员说明 · 回执 {result.receipt} · 引用值 {result.value}</small><p>{result.finding}</p></div>}
    <Button tone="quiet" onClick={()=>download('result-'+task.task_id+'.json',task.output!)}><Download/>下载原始成果</Button>
  </>
}

function HumanReview({e,review}:{e:Editor,review:View<'reviews'>}){
  const [comment,set]=useState('')
  const [choice,select]=useState('')
  const [checked,mark]=useState<string[]>([])
  const req=review.data.request
  const ready=checked.length===req.required_checks.length
  return <div className="work-decision">
    <b>需要你独立复核</b>
    <small>核对下方证据后，逐项确认。此操作只决定本项任务能否通过，整批成果还需最后验收。</small>
    {req.evidence.map(row=><ReadEvidence evidence={row} key={row.id} reviewId={review.id}/>)}
    {req.required_checks.map(c=><label className="check" key={c.key}>
      <input type="checkbox" checked={checked.includes(c.key)} onChange={ev=>mark(ev.target.checked?[...checked,c.key]:checked.filter(x=>x!==c.key))}/>
      已依据以上版本核对 · {c.text}</label>)}
    <Field name="评审理由"><textarea rows={2} maxLength={600} value={comment} onChange={ev=>set(ev.target.value)}/></Field>
    <Field name="复核结果"><select value={choice} onChange={ev=>select(ev.target.value)}>
      <option value="">全部符合</option>
      {req.required_checks.map(c=><option key={c.key} value={c.key}>不通过 · {c.text}</option>)}
    </select></Field>
    <Button disabled={!comment.trim()||(!choice&&!ready)||e.busy||e.offline||!!e.paused||!!e.uncertain}
      onClick={()=>e.assess(review,choice,comment)}>{choice?'提交不通过意见':'提交独立评审'}</Button>
  </div>
}

function Decision({e,record:r}:{e:Editor,record:WorkRecord}){
  const [selected,set]=useState<Action>()
  const [tid,pick]=useState('')
  const [comment,write]=useState('')
  const [seen,mark]=useState(false)
  const locked=e.busy||e.offline||!!e.uncertain
  const revisable=r.tasks.filter(t=>t.can_return)
  const ready=r.state==='submitted'&&!r.gaps.length
  const spent=r.tasks.filter(t=>t.rounds>1&&!t.can_return).map(t=>t.key)
  if(['stopped','accepted'].includes(r.state)||e.receipt?.data.delivery_state==='accepted')return null
  if(!selected)return <>
    {ready&&!!spent.length&&<p className="notice warning" role="status">
      任务 {spent.join('、')} 的返工次数已用完。自动重做和手动退回共用次数，涉及这些任务的修改需要重新送审。
    </p>}
    {ready&&!spent.length&&!revisable.length&&<p className="notice warning" role="status">
      本版已无法退回。请核对返工次数、授权期限和额度，需要修改请重新送审。
    </p>}
    <div className="actions">
    {ready&&<Button tone="primary" disabled={locked||!!e.paused} onClick={()=>set('accept')}><Check/>验收成果</Button>}
    {ready&&!!revisable.length&&<Button disabled={locked||!!e.paused} onClick={()=>{pick(revisable[0].task_id);set('return')}}><RotateCcw/>退回返工</Button>}
    <Button disabled={locked} tone="quiet" onClick={()=>set('stop')}><Square/>停止执行</Button>
    </div>
  </>
  return <div className="work-decision">
    <strong>{titles[selected]} · v{r.version}</strong>
    {selected==='return'&&<Field name="退回的任务" hint="只重做该任务及其受影响的后继，沿用本次已批准的模型和上限。返工意见会发给该任务的模型。">
      <select value={tid} onChange={ev=>pick(ev.target.value)}>{revisable.map(t=><option key={t.task_id}
        value={t.task_id}>{t.key} · {tools[t.method]}</option>)}</select>
    </Field>}
    {selected==='stop'&&<p>将阻止新的执行，撤销在途租约。已发出的请求仍可能计费，历史成果和费用记录会保留。</p>}
    <Field name={selected==='return'?'返工要求':'备注（可选）'}><textarea rows={2} maxLength={600} value={comment} onChange={ev=>write(ev.target.value)}/></Field>
    {selected==='accept'&&<label className="check"><input type="checkbox" checked={seen} onChange={ev=>mark(ev.target.checked)}/>
      {r.tasks.some(t=>t.method==='study')?
        '已核对引用、数据字典、复算和差异。签收范围仅含已核验成果，排除未核验的模型原始说明。':
        '我已核对各项成果、材料版本、说明和核验依据，同意签收。'}</label>}
    <small>本次签认摘要 · {r.digest}</small>
    <div className="actions"><Button disabled={e.busy} onClick={()=>{set(undefined);mark(false);write('')}}>取消</Button>
      <Button tone={selected==='stop'?'danger':'primary'}
        disabled={locked||(selected!=='stop'&&!!e.paused)||(selected==='return'&&(!comment.trim()||!tid))||(selected==='accept'&&!seen)}
        onClick={()=>e.decide(r,selected,selected==='return'?tid:null,comment)}>确认{titles[selected]}</Button></div>
  </div>
}

export function WorkReceipt({e,append}:{e:Editor,append?:()=>void}){
  const r=e.row!.delivery!
  const {model}=e.app
  const done=r.tasks.filter(t=>t.current).length
  const study=r.tasks.some(t=>t.method==='study')
  const work=e.review!.work!
  const reviews=model.all('reviews').filter(v=>v.data.status==='pending'&&v.data.reviewer_kind==='human')
  const manual=r.tasks.filter(t=>reviews.some(v=>v.data.request.task_id===t.task_id))
  return <section className="work-delivery" aria-label="团队交付" data-state={r.state}>
    <div className="work-outcome">
      <div className="split"><h3>{e.doc.project_name}</h3>
        <Pill state={r.state==='accepted'?'succeeded':r.state==='submitted'||manual.length?'review':r.state}>
          {manual.length?'等待人工复核':stateNames[r.state]}</Pill></div>
      <div className="work-steps"><span>方案已批准</span><ArrowRight/><span>独立核验 {done} / {r.tasks.length}</span>
        <ArrowRight/><span>{r.state==='accepted'?'已签收':'由你验收'}</span></div>
      <div className="work-progress"><i style={{width:100*done/Math.max(1,r.tasks.length)+'%'}}/></div>
      <div className="work-stats">
        <span>请求次数<strong>{r.calls} / {work.calls}</strong></span>
        <span>已占额度<strong>{price(r.committed_micro)}</strong></span>
        <span>待用预留<strong>{price(r.held_micro)}</strong></span>
        <span>按量估算<strong>{r.estimated_micro===null?'待核对':price(r.estimated_micro)}</strong></span>
      </div>
      <small>仅含本批执行。费用按未缓存单价估算，未决请求按单次上界占额。拟案费用另列。</small>
      {r.gaps.map(g=><small key={g}>{g.split(' · ').map(x=>reasons[x]??x).join(' · ')}</small>)}
      {manual.map(t=><Button key={t.task_id} onClick={()=>{
        const target=document.getElementById('review-'+t.task_id)
        target?.focus({preventScroll:true})
        target?.scrollIntoView({block:'start'})
      }}>查看任务 {t.key} 的人工复核项<ArrowRight/></Button>)}
      {!!r.summary&&<details open={r.state==='submitted'}><summary>负责人汇总 · {study?'原文摘录与独立复算':'来自核验通过的成员说明'}</summary>
        {study?<div className="study-brief">{r.summary.split('\n').map((line,i)=>
          <p key={i} className={line.endsWith(' · 超出容差')?'mismatch':line.startsWith('另算 · ')?'derived':''}>{line}</p>
        )}</div>:<p>{r.summary}</p>}</details>}
    </div>
    {r.tasks.map(t=>{
      const slot=work.assignments.find(a=>a.key===t.key)!
      const review=reviews.find(v=>v.data.request.task_id===t.task_id)
      return <article key={t.task_id} className="work-proof">
        <div className="split"><span className="work-person"><span className="work-node">{t.key.slice(0,2)}</span>
          <strong>{slot.name}</strong> · {tools[t.method]}</span><Pill state={t.state}>{t.current?(study?'证据已核验':'已核验'):t.state==='succeeded'?'凭据失效':label(t.state)}</Pill></div>
        <small>{slot.model} · {slot.tool} · 执行 {t.rounds} 轮</small>
        {t.reason&&<p>{reasons[t.reason]??t.reason}</p>}
        {t.feedback&&<p>修订依据 · {t.feedback}</p>}
        <Deliverable task={t}/>
        {review&&<div id={'review-'+t.task_id} tabIndex={-1}><HumanReview key={review.id} e={e} review={review}/></div>}
        <details><summary>核对身份、用量与证据</summary>
          <Info rows={[['身份',t.identity_id],['任务',t.task_id],['执行',t.run_id??'待领取'],
            ['排队',millis(t.wait_ms)],['执行用时',millis(t.service_ms)],['工具耗时',t.tool_us+' µs'],
            ['输入清单',t.input_hash??'待生成'],['工具参数摘要',t.args_digest??'待运行'],
            ['成果摘要',t.sha256??'待提交'],['核验记录',t.review_id??'尚未通过']]}/>
          {t.reader&&<Info rows={[['只读 MCP', t.reader.tool+' · '+t.reader.protocol],['快照摘要',t.reader.source],
            ['工具清单',t.reader.tool_digest],['读取参数',t.reader.args],['读取结果',t.reader.reply]]}/>}
          {model.all('turns').filter(x=>x.data.run_id===t.run_id).map(x=><p key={x.id}>{x.data.provider} · {label(x.data.state)} · 输入 {x.data.input_tokens??'未知'} / 输出 {x.data.output_tokens??'未知'} Token · {x.data.receipt??'无回执'}</p>)}
          {t.review_id&&model.find('reviews',t.review_id)?.data.evidence.map(ev=>
            <ReadEvidence key={ev.id} reviewId={t.review_id!} evidence={ev}/>)}
        </details>
      </article>
    })}
    {!!r.inbox.length&&<details className="work-proof"><summary>成员交接 · {r.inbox.length} 条</summary>
      {r.inbox.map(m=><div key={m.id} className="work-role">
        <b>{model.name('agents',m.sender)} → {model.name('agents',m.receiver)}</b>
        <small>消息 {short(m.id)} · 产物 {short(m.artifact.id)} v{m.artifact.version}</small>
        <p>{['接收','读取','接单','应答','核验'].map((text,i)=>{
          const event=[m.received_at,m.read_at,m.accepted_at,m.replied_at,m.verified_at][i]
          return event?text+' '+date(event):'待'+text
        }).join(' · ')}</p><code>{m.artifact.sha256}</code></div>)}
    </details>}
    <details><summary>方案 v{e.review!.data.number} · 任务图 v{r.graph_revision} · 额度与记录</summary>
      <Schedule work={work} draft={e.review!.draft}/>
      <p>团队 {r.team_id}</p><p>本批回执 {r.application_id} · v{r.version}</p>
      <code>{r.digest}</code>
      {r.timing&&<Info rows={[['同时执行峰值',String(r.timing.peak)],
        ['排队时长 P95',millis(r.timing.p95_wait_us/1000)],['最长依赖链执行用时',millis(r.timing.service_path_us/1000)]]}/>}
      {r.trace&&<Button onClick={()=>download('timings.json',r.trace!)}><Download/>导出匿名排队时序</Button>}
    </details>
    {r.decisions.map(d=><p key={d.digest}>{date(d.at)} · {titles[d.action as Action]}{d.comment&&' · '+d.comment}</p>)}
    <Decision key={r.application_id+(['submitted','accepted'].includes(r.state)?r.digest:'')} e={e} record={r}/>
    <div className="actions"><Button tone="quiet" disabled={e.busy||e.offline} onClick={e.reload}><RefreshCw/>核对最新进度</Button>
      {append&&r.state==='accepted'&&<Button tone="soft" onClick={append}>继续向这个项目追加任务<ArrowRight/></Button>}</div>
  </section>
}
