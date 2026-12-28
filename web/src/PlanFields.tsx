
import {useState,type ChangeEvent} from 'react'
import {FileText,Plus,Trash2,X} from 'lucide-react'
import type {IntakeDraft as Draft,IntakeOpen} from './contract.generated'
import {Button,Field,Fields,Options,useApp,ErrorNotice} from './ui'
import {date,localDate,short} from './model'
import {attachment} from './Chat'
import {WorkPolicy,ManagedTemplates,tools,header} from "./WorkPolicy"
import {Destination,MissionLinks,TargetSummary} from './ProjectTarget'

export type Initial={id?:string,person?:string,space?:string,goal?:string,source?:IntakeOpen['source'],
  projectName?:string,target?:Draft['target'],material?:Draft['material']}
type Edit={doc:Draft,patch:(change:Partial<Draft>)=>void}
type Task=Draft['tasks'][number]
export const methods:Record<string,string>={stats:'均值统计',report:'可追溯报告',text_stats:'文本计数',checklist:'人工核对清单'}
export const scopes:Record<Draft['receiver'],string>={manual:'手工拟案',coordinator:'总协调者',space:'空间负责人',agent:'指定智能体'}
export function blank(initial:Initial,chief?:string,contact?:string|null):Draft{
  const id=initial.person??contact??null
  return {goal:initial.goal??'',project_name:initial.projectName??'',space_name:initial.space?'':'个人工作区',space_id:initial.space??null,
    receiver:initial.source?.prepared_at===null?'coordinator':id?initial.space&&contact===id?'space':id===chief?'coordinator':'agent':'manual',identity_id:id,
    ...(initial.target?{target:initial.target}:{}),limit:4,material:initial.material??null,reference:null,valid_until:null,criteria:[],tasks:[],clarification:''}
}

function Material({doc:d,patch}:Edit){
  const {model}=useApp()
  const [error,setError]=useState('')
  const items=model.all('knowledge_versions').filter(v=>{
    const info=model.find('knowledge',v.data.item_id)
    return info?.data.visibility==='global'&&info.data.head_accepted_id===v.id&&v.data.status==='accepted'
  })
  async function choose(e:ChangeEvent<HTMLInputElement>){
    const file=e.target.files?.[0]
    e.target.value=''
    if(!file)return
    setError('')
    try{
      const material=await attachment(file,8192)
      const names=header(material.text)
      patch({material,reference:null,...(d.orchestration?{orchestration:{...d.orchestration,columns:names.length>=5?names.slice(0,5):[]}}:{})})
    }
    catch(e){setError(e instanceof Error?e.message:'文件读取失败')}
  }
  return <div className="intake-input">
    <div className="split"><h3>来源材料</h3><small>可稍后补充 · 最多 8,192 字节</small></div>
    <p className="muted">超过 2,048 字节的材料，拟案时只发送文件名和大小，不发送文件正文。核对预览中的所选列名与目标。执行时按已批准的工具和范围处理。</p>
    <Fields>
      <Field name="本地文件" hint="UTF-8 文本、Markdown 或 CSV。只读所选文件。">
        <input type="file" accept=".txt,.csv,.md" onChange={e=>void choose(e)}/>
      </Field>
      <Field name="或引用全局知识" hint="仅限当前已验收版本。不会继承其他项目的访问权。">
        <select value={d.reference?.version_id??''} disabled={!items.length&&!d.reference} onChange={e=>{
          const item=items.find(i=>i.id===e.target.value)
          patch({reference:item?{item_id:item.data.item_id,version_id:item.id,version:item.version,sha256:item.data.sha256}:null,material:null})
        }}>
          <option value="">{items.length?'选择版本':'暂无可用版本'}</option>
          {items.map(v=><option key={v.id} value={v.id}>v{v.data.revision} · {v.data.body?.slice(0,30)} · {short(v.id)}</option>)}
        </select>
      </Field>
    </Fields>
    <ErrorNotice error={error}/>
    {(d.material||d.reference)&&<>
      <div className="split"><span className="link"><FileText/>{d.material?.name??'知识快照'} · {short(d.material?.sha256??d.reference?.sha256)}</span>
        <Button tone="quiet" onClick={()=>patch({reference:null,material:null,valid_until:null})}><X/>移除材料</Button></div>
      <details><summary>核对原文与摘要</summary><pre>{d.material?.text??items.find(v=>v.id===d.reference?.version_id)?.data.body??'所选版本已失效'}</pre>
        <code>{d.material?.sha256??d.reference?.sha256}</code></details>
      <Field name="材料有效期" hint="可选，按本机时间。材料到期后需重新核对。"><input type="datetime-local" value={localDate(d.valid_until)} onChange={e=>
        patch({valid_until:e.target.value?new Date(e.target.value).toISOString():null})}/></Field>
    </>}
  </div>
}

export function Brief({doc:d,patch,question,feedback,direct}:{question?:string|null,feedback?:string|null,direct?:boolean}&Edit){
  const {model}=useApp()
  const people=model.directory
  const chief=people.find(p=>p.data.coordinator)
  const active=model.all('spaces').filter(s=>s.data.state==='active')
  const space=model.find('spaces',d.space_id)
  const receiver=model.find('identities',d.identity_id)
  const name=(id:string)=>model.name('identities',id)
  const select=(receiver:Draft['receiver'])=>{
    patch({receiver,identity_id:receiver==='coordinator'?chief?.id??null:receiver==='space'?space?.data.contact_id??null:
      receiver==='agent'?d.identity_id??people[0]?.id??null:null})
  }
  return <div className="plan-pane">
    {feedback&&<div className="plan-callout"><b>退回意见</b><p>{feedback}</p></div>}
    {question&&<div className="plan-callout"><b>{d.identity_id?name(d.identity_id):'接收人'} · {d.clarification.trim()?'已补充':'待澄清'}</b><p>{question}</p></div>}
    {question&&<Field name="补充口径"><textarea value={d.clarification} rows={2} maxLength={600} onChange={e=>patch({clarification:e.target.value})}/></Field>}
    <Field name="委托目标" hint="先写下希望交付的结果。内容不完整也能存为本地草稿。">
      <textarea aria-label="委托目标" rows={3} maxLength={2048} placeholder="例如，核对这份样本，给出可追溯的统计报告。" value={d.goal} onChange={e=>patch({goal:e.target.value})}/>
    </Field>
    {d.target&&<Destination doc={d} patch={patch}/>}
    <Fields>
      {!d.target&&<>
      <Field name="所属空间"><select aria-label="所属空间" value={d.space_id??''} onChange={e=>{
        const target=model.find('spaces',e.target.value)
        patch({space_id:target?.id??null,...(d.receiver==='space'?{identity_id:target?.data.contact_id??null}:{})})
      }}>
        <Options items={active} placeholder="批准时新建空间"/>
      </select></Field>
      {!d.space_id?<Field name="新空间名称"><input value={d.space_name} maxLength={240} onChange={e=>patch({space_name:e.target.value})}/></Field>:
        <div className="route-note"><small>空间负责人</small><b>{space?.data.contact_id?name(space.data.contact_id):'未指定'}</b></div>}
      <Field name="项目名称"><input value={d.project_name} maxLength={240} placeholder="可由负责人建议" onChange={e=>patch({project_name:e.target.value})}/></Field>
      </>}
      <Field name="本地执行次数上限" hint={d.orchestration?"各项执行、委派、恢复和返工分别计数。":"每项本地任务占用一次，执行不调用模型。"}>
        <input type="number" min={1} max={64} value={d.limit||''} onChange={e=>patch({limit:Number(e.target.value)})}/>
      </Field>
    </Fields>
    {!direct&&<div className="plan-routes" role="group" aria-label="拟案方式">
      {Object.entries(scopes).map(([mode,text])=><button key={mode} type="button" aria-pressed={d.receiver===mode}
        disabled={mode==='coordinator'&&!chief||mode==='space'&&!space?.data.contact_id||mode==='agent'&&!people.length}
        onClick={()=>select(mode as Draft['receiver'])}>{text}</button>)}
    </div>}
    {d.receiver==='agent'&&<Field name="指定接收人"><select value={d.identity_id??''} onChange={e=>patch({identity_id:e.target.value||null})}>
      <Options items={people} placeholder="请选择" display={p=>name(p.id)}/>
    </select></Field>}
    {d.receiver!=='manual'?<div className="route-note"><strong>{receiver?name(receiver.id):'接收人已失效'}</strong>
      <small>{receiver?.data.role} · {receiver?.data.primary_id?'发送前可选择主备连接':'请先在设置中为接收人分配已验证的模型。'}</small>
      {d.clarification&&!question&&<small>补充口径 · {d.clarification}</small>}
    </div>:<small>手工填写标准与任务，无需模型凭据。拟案方式不可用时，请先创建身份或指定空间负责人。</small>}
    <Material doc={d} patch={patch}/>
    <WorkPolicy doc={d} patch={patch}/>
  </div>
}

function keyFor(items:{key:string}[],prefix:string){
  let n=1
  while(items.some(i=>i.key===prefix+n))n++
  return prefix+n
}
function next(values:string[],key:string){
  return values.includes(key)?values.filter(k=>k!==key):[...values,key]
}
const single=(key:string,method:string,objective:string,covers:string[]=[],depends_on:string[]=[]):Task=>({
  key,method,objective,covers,depends_on,assignee_id:null,
})

export function Tasks({doc:d,patch}:Edit){
  const {model}=useApp()
  const people=model.directory
  const update=(i:number,change:Partial<Task>)=>patch({tasks:d.tasks.map((t,j)=>j===i?{...t,...change}:t)})
  const assign=(v:string)=>patch({tasks:d.tasks.map(t=>({...t,assignee_id:v||null}))})
  const local=(...args:Parameters<typeof single>):Task=>({...single(...args),assignee_id:d.target?.executor_id??null})
  const preset=(both:boolean)=>patch(both?{
    tasks:[local('A','stats','计算样本数、总和与均值',['C1']),local('B','report','引用 A 的样本数、总和与均值生成报告',['C2'],['A'])],
    criteria:[{key:'C1',text:'计算正确'},{key:'C2',text:'报告可追溯'}],
  }:{tasks:[local('A','text_stats','统计行数和字符数并核对文件摘要',['C1'])],criteria:[{key:'C1',text:'文本计数正确'}]})
  return <div className="plan-pane">
    {d.orchestration&&!d.tasks.length&&!d.criteria.length&&<ManagedTemplates doc={d} patch={patch}/>}
    {!d.orchestration&&!d.tasks.length&&!d.criteria.length&&<div className="plan-callout">
      <h3>从空白编排，或选用本地模板</h3>
      <small>均值统计读取表头 x 的单列整数 CSV，按四舍六入五成双保留一位小数。文本计数读取固定文本。</small>
      <div className="actions"><Button onClick={()=>preset(true)}>均值与报告</Button><Button onClick={()=>preset(false)}>文本计数</Button></div>
    </div>}
    <div className="split"><h3>验收标准 · {d.criteria.length}</h3>
      <Button disabled={d.criteria.length>=16} onClick={()=>patch({criteria:[...d.criteria,{key:keyFor(d.criteria,'C'),text:''}]})}><Plus/>添加标准</Button></div>
    {d.criteria.map(({key,text},i)=><div key={key} className="criterion-line"><code>{key}</code>
      <input value={text} maxLength={300} aria-label={'验收标准 '+key} placeholder="说明可核对的结果" onChange={e=>patch({
        criteria:d.criteria.map((r,j)=>i===j?{...r,text:e.target.value}:r)})}/>
      <Button tone="icon" aria-label={'删除标准 '+key} onClick={()=>patch({criteria:d.criteria.filter((_,j)=>i!==j),
        tasks:d.tasks.map(t=>({...t,covers:t.covers.filter(c=>c!==key)}))})}><Trash2/></Button></div>)}
    <div className="split"><h3>任务与依赖 · {d.tasks.length}</h3>
      <Button disabled={d.tasks.length>=16} onClick={()=>patch({tasks:[...d.tasks,{...single(keyFor(d.tasks,'T'),d.orchestration?'memo':'checklist',''),
        assignee_id:d.orchestration?null:d.target?.executor_id??d.tasks[0]?.assignee_id??null}]})}><Plus/>添加任务</Button></div>
    {!d.orchestration&&d.target&&<p>本批执行人 · {d.target.executor_id?model.name('identities',d.target.executor_id):'新建受限本地身份'}。可在委托内容中调整。</p>}
    {!d.orchestration&&!d.target&&!!d.tasks.length&&<Field name="本项目执行人" hint="所有任务共用一个受限本地执行身份。模型连接、其他项目权限和工具授权不会转移。">
      <select value={d.tasks[0].assignee_id??''} onChange={e=>assign(e.target.value)}>
        <Options items={people} placeholder="批准时建立本地执行身份" display={p=>model.name('identities',p.id)}/>
      </select>
    </Field>}
    {d.tasks.map((t,i)=><article key={t.key} className="plan-task">
      <div className="split"><code>{t.key}</code><Button tone="icon" aria-label={'删除任务 '+t.key}
        onClick={()=>patch({tasks:d.tasks.filter((_,j)=>j!==i).map(r=>({...r,depends_on:r.depends_on.filter(k=>k!==t.key)})),
          ...(d.target?{target:{...d.target,mappings:d.target.mappings.filter(m=>m.task_key!==t.key)}}:{})})}><Trash2/></Button></div>
      <Fields>
        <Field name={'任务内容 '+t.key}><input maxLength={400} value={t.objective} onChange={e=>update(i,{objective:e.target.value})}/></Field>
        <Field name={'执行方法 '+t.key}><select value={t.method} onChange={e=>update(i,{method:e.target.value})}>
          {Object.entries(d.orchestration?tools:methods).map(([key,name])=><option key={key} value={key}>{name}</option>)}
        </select></Field>
      </Fields>
      {d.orchestration&&<Field name={'执行身份 '+t.key}><select value={t.assignee_id??''} onChange={e=>update(i,{assignee_id:e.target.value||null})}>
        <Options items={people.filter(p=>!d.orchestration?.pool.length||d.orchestration.pool.includes(p.id))}
          placeholder="根据模型、岗位和额度自动分配" display={p=>model.name('identities',p.id)}/>
      </select></Field>}
      {t.method==='checklist'&&<small>仅生成核对清单，结果必须交给人判断。</small>}
      <div className="plan-options"><small>前置任务</small>{d.tasks.filter(r=>r.key!==t.key).map(p=>
        <label className="check" key={p.key}><input type="checkbox" aria-label={t.key+' 依赖 '+p.key} checked={t.depends_on.includes(p.key)}
          onChange={()=>update(i,{depends_on:next(t.depends_on,p.key)})}/>{p.key}</label>)}
        {d.tasks.length===1&&<small>无</small>}</div>
      <div className="plan-options"><small>覆盖标准</small>{d.criteria.map(c=>
        <label className="check" key={c.key}><input type="checkbox" aria-label={t.key+' 覆盖 '+c.key} checked={t.covers.includes(c.key)}
          onChange={()=>update(i,{covers:next(t.covers,c.key)})}/>{c.key}</label>)}
        {!d.criteria.length&&<small>请先添加标准</small>}</div>
      {d.target&&<MissionLinks doc={d} patch={patch} task={t.key}/>}
    </article>)}
    <small>本地执行上限为 {d.limit} 次。无法自动验证的标准交由人工复核。送审后可退回修改或另存新版。</small>
  </div>
}

export function Document({doc:d}:{doc:Draft}){
  const {model}=useApp()
  const assignee=d.tasks.find(t=>t.assignee_id)?.assignee_id
  return <div className="plan-pane">
    <div><h2>{d.project_name}</h2><p className="body-text">{d.goal}</p></div>
    {d.target&&<TargetSummary target={d.target}/>}
    <div className="plan-facts">
      <div><small>空间</small><strong>{d.space_id?model.name('spaces',d.space_id):'新建 · '+d.space_name}</strong></div>
      <div><small>接收人</small><strong>{d.identity_id?model.name('identities',d.identity_id):'手工拟案'}</strong></div>
      <div><small>执行身份</small><strong>{d.orchestration?'按任务匹配':assignee?model.name('identities',assignee):'新建 · 本地执行'}</strong></div>
      <div><small>执行上限</small><strong>{d.orchestration?d.orchestration.max_calls+" 次 · $"+d.orchestration.max_micro_usd/1e6:d.limit+" 次 · $0"}</strong></div>
    </div>
    {d.clarification&&<div className="plan-callout"><b>确认口径</b><p>{d.clarification}</p></div>}
    {(d.material||d.reference)&&<details><summary>固定输入 · {d.material?.name??'全局知识'} {d.valid_until?' · '+date(d.valid_until)+' 到期':''}</summary>
      <code>{d.material?.sha256??d.reference?.sha256}</code><pre>{d.material?.text??model.find('knowledge_versions',d.reference?.version_id)?.data.body??'版本已失效'}</pre></details>}
    {d.orchestration&&<details><summary>执行与工具范围</summary>
      {d.tasks.some(t=>t.method==='compare')&&<p>编号、分组、原值、新值、单位依次为 {d.orchestration.columns.join('、')}。同编号以最后一行修正为准，缺失单列。</p>}
      {d.orchestration.study&&<p>{d.orchestration.study.source} · {d.orchestration.study.locator} · {d.orchestration.study.group} / {d.orchestration.study.value} · {d.orchestration.study.metric} · {d.orchestration.study.dictionary}</p>}
      {d.orchestration.engineering&&<code>{d.orchestration.engineering.case_id} · {d.orchestration.engineering.digest}</code>}
      <p>本地执行最多 {d.limit} 次。模型请求最多 {d.orchestration.max_calls} 次。允许备用模型 · {d.orchestration.allow_backup?'是':'否'}</p>
    </details>}
    <h3>验收标准</h3>
    {d.criteria.map(c=><div className="criterion-line" key={c.key}><code>{c.key}</code><b>{c.text}</b></div>)}
    <h3>任务依赖与验收映射</h3>
    {d.tasks.map(t=><div className="plan-task" key={t.key}><strong>{t.key} · {t.objective}</strong>
      <small>{methods[t.method]??tools[t.method]} · 前置 {t.depends_on.join('、')||d.target?.after_task_ids.map(id=>short(id)).join('、')||'无'} · 覆盖 {t.covers.join('、')||'前置任务'}</small>
    </div>)}
  </div>
}
