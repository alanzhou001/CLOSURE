import {useState} from 'react'
import {BookMarked, GitCompare, Share2} from 'lucide-react'
import {date,short,type Model} from './model'
import type {View,FacetIndex,RecipeLicense} from './contract.generated'
import {ActionForm,Button,Entries,Field,Info,Options,Section,str,useApp} from './ui'
import {Reference} from './Portfolio'

type Facet=View<'facets'>
type Skill=View<'recipes'>
type Access=View<'licenses'>
const categories={fact:'已接受事实',hypothesis:'待核假设',counterexample:'反例'}
const scopes={project:'项目',space:'所在空间',identity:'指定身份'}
const access={read:'只读',execute:'可执行',revoked:'已收回'}

function Members({pid,id}:{pid:string,id?:string|null}){
  const {model}=useApp()
  const members=model.all('participations').filter(p=>p.data.state==='active'&&p.data.project_id===pid&&(!id||p.data.identity_id===id))
  return <Field name="项目成员"><select required name="identity" key={pid}>
    <option value="">{members.length?'选择项目内的有效身份':'请先绑定项目成员'}</option>
    {members.map(m=><option key={m.id} value={m.data.identity_id}>{model.name('identities',m.data.identity_id)} · {m.data.role||short(m.id)}</option>)}
  </select></Field>
}

function Target({exclude,identity}:{exclude?:string,identity?:string|null}){
  const {model}=useApp()
  const [pid,pick]=useState('')
  return <>
    <Field name="目标项目"><select required value={pid} name="pid" onChange={e=>pick(e.target.value)}>
      <Options items={model.all('projects').filter(p=>p.id!==exclude)} placeholder="选择项目"/></select></Field>
    <Members pid={pid} id={identity}/>
  </>
}

function Index({v,pid}:{v:View<'knowledge_versions'>,pid:string}){
  const [scope,pick]=useState<FacetIndex['scope']>('project')
  return <ActionForm submit="确认分类" build={f=>({type:'facet.index',expected_version:v.version,payload:{
    version_id:v.id,category:str(f,'kind') as FacetIndex['category'],scope,identity_id:str(f,'identity')||null,context:str(f,'context')}})}>
    <p>固定 v{v.data.revision}。接受材料只确认其来源，假设仍需验证。跨项目读取另需定向授权。</p>
    <Field name="类别"><select name="kind" defaultValue="hypothesis">{Object.entries(categories).map(([k,v])=><option key={k} value={k}>{v}</option>)}</select></Field>
    <Field name="适用范围"><select value={scope} onChange={e=>pick(e.target.value as FacetIndex['scope'])}>
      {Object.entries(scopes).map(([k,v])=><option key={k} value={k}>{v}</option>)}</select></Field>
    {scope==='identity'&&<Members pid={pid}/>}
    <Field name="适用条件"><textarea required name="context" placeholder="样本、条件与局限"/></Field>
    <small>项目材料可单独授权给其他项目。空间限定同一空间，身份限定同一成员。</small>
  </ActionForm>
}

export function IndexAction({v}:{v:View<'knowledge_versions'>}){
  const {model,session,open,project}=useApp()
  const item=model.find('knowledge',v.data.item_id)
  if(!session.portfolio||!item||item.data.visibility!=='project'||item.data.project_id!==project?.id)return null
  return model.find('facets',v.id)?<Reference k="facets" id={v.id}>查看分类和分享</Reference>:
    item.data.head_accepted_id===v.id?<Button onClick={()=>open('分类并固定来源',<Index v={v} pid={item.data.project_id}/>)}><BookMarked/>纳入记忆索引</Button>:null
}

const purpose=<Field name="使用目的"><input name="purpose" required maxLength={120} placeholder="与追加任务目标完全一致"/></Field>
function Share({r}:{r:Facet}){
  return <ActionForm preview submit="授权此版本" build={f=>({type:'disclosure.grant',expected_version:r.version,payload:{
    facet_id:r.id,project_id:str(f,'pid'),identity_id:str(f,'identity'),purpose:str(f,'purpose'),expires_at:new Date(str(f,'expires')).toISOString()}})}>
    <p>仅限 {categories[r.data.category]} · v{r.data.revision} · {r.data.context}。不分享原始附件和私聊。</p>
    <Target exclude={r.data.project_id} identity={r.data.identity_id}/>{purpose}
    <Field name="到期时间（本地）"><input name="expires" required type="datetime-local"/></Field>
    <small>仅限具备知识与上下文读取权限的项目成员。收回、更正或过期会令引用此版本的结论失效。</small>
  </ActionForm>
}

function Freeze({pid}:{pid:string}){
  return <ActionForm submit="检索并固定版本" build={f=>({type:'retrieval.freeze',expected_version:null,payload:{
    project_id:pid,identity_id:str(f,'identity'),purpose:str(f,'purpose'),limit_bytes:Number(str(f,'limit')),query:str(f,'query')}})}>
    <Members pid={pid}/>{purpose}
    <Field name="检索词"><input name="query" required maxLength={120} defaultValue="*"/></Field>
    <Field name="上下文字节上限"><input name="limit" type="number" min={1} max={65536} required defaultValue={2048}/></Field>
    <small>星号匹配当前授权下的所有材料，按新到旧选入。仅对具备知识和上下文权限的身份生效。追加任务可选不超过 2,048 字节的有效快照。本次不调用模型。</small>
  </ActionForm>
}

function Propose({task,prev}:{task:View<'tasks'>,prev?:Skill}){
  return <ActionForm submit="提交待检版本" build={f=>({type:'recipe.propose',expected_version:task.version,payload:{
    task_id:task.id,previous_id:prev?.id??null,name:prev?.data.name??str(f,'name'),description:str(f,'description'),
    columns:str(f,'cols').split(',').map(x=>x.trim())}})}>
    <small>基于签收时的复算证据。在隔离检查通过前不生效，不自动写入记忆。</small>
    <Field name="技能名称"><input name="name" maxLength={100} required readOnly={!!prev} defaultValue={prev?.data.name}/></Field>
    <Field name="操作说明"><textarea name="description" maxLength={600} required defaultValue={prev?.data.description}/></Field>
    <Field name="原始五列名（记录、分组、起值、终值、单位）">
      <input name="cols" required defaultValue={prev?.data.columns.join(',')} placeholder="按签收任务的列映射填写，英文逗号隔开"/></Field>
  </ActionForm>
}

function accepted(model:Model,id:string){
  return model.all('applications').some(a=>a.data.delivery_state==='accepted'&&a.data.task_ids.includes(id))
}

export function SkillAction({task}:{task:View<'tasks'>}){
  const {model,session,open}=useApp()
  const p=session.portfolio
  if(!p)return null
  const can=!task.data.stale&&accepted(model,task.id)&&p.queue.some(q=>q.task_id===task.id&&q.lane==='table.difference')
  return <>
    {can&&<Button onClick={()=>open('从签收任务提议技能',<Propose task={task}/>)}><GitCompare/>提议复算技能</Button>}
    {model.all('recipes').filter(x=>x.data.task_id===task.id).map(r=><Reference key={r.id} k="recipes" id={r.id}/>)}
  </>
}

function Permit({r,grant}:{r:Skill,grant?:Access}){
  return <ActionForm preview submit="保存权限" build={f=>({type:'recipe.license',expected_version:grant?.version??null,payload:{
    recipe_id:r.id,project_id:grant?.data.project_id??str(f,'pid'),identity_id:grant?.data.identity_id??str(f,'identity'),
    permission:str(f,'access') as RecipeLicense['permission']}})}>
    <small>{r.data.name} · v{r.data.revision}。仅授权此版本。执行仍需具备本项目文件和上下文权限。</small>
    {grant?<><Reference k="projects" id={grant.data.project_id}/><Reference k="identities" id={grant.data.identity_id}/></>:<Target/>}
    <Field name="权限"><select name="access" defaultValue={grant?.data.permission??'read'}>
      {Object.entries(access).filter(([k])=>k!=='revoked'||grant).map(([k,v])=><option key={k} value={k}>{v}</option>)}</select></Field>
  </ActionForm>
}

function Invoke({grant}:{grant:Access}){
  const {model}=useApp()
  const files=model.within('artifacts',grant.data.project_id).filter(a=>a.data.mime==='text/csv'&&!a.data.run_id&&!a.data.stale)
  return <ActionForm submit="隔离执行" build={f=>({type:'recipe.invoke',expected_version:grant.version,payload:{license_id:grant.id,source_id:str(f,'source')}})}>
    <small>在本地以授权身份运行固定的差异计算工具，仅使用此项目导入的 CSV。不会向模型发送数据。</small>
    <Field name="来源 CSV"><select required name="source"><Options items={files} display={file=>model.name('artifacts',file.id)+' · '+short(file.id)} placeholder="选择源文件"/></select></Field>
  </ActionForm>
}

function Reader({pid}:{pid:string}){
  const {model}=useApp()
  const project=model.find('projects',pid)
  if(!project)return null
  const choices=model.directory.filter(i=>!model.all('participations').some(m=>m.data.project_id===pid&&m.data.identity_id===i.id&&m.data.state==='active'))
  return <ActionForm preview submit="确认项目读取权" build={f=>({type:'participation.reader',expected_version:project.version,
    payload:{project_id:pid,identity_id:str(f,'identity')}})}>
    <Field name="长期成员"><select required name="identity"><Options items={choices} placeholder="选择尚未参与的成员"/></select></Field>
    <p>为「{project.data.name}」建立可撤销的长期参与关系。允许该成员按授权读取项目上下文、知识和文件，直至撤销。</p>
    <small>没有任务执行、外部调用、转授权或写入权限。成员的跨项目材料仍需单独分享。在项目详情中查看和撤销参与关系。</small>
  </ActionForm>
}

export function ReusePanel(){
  const {model,project,open,session}=useApp()
  if(!project||!session.portfolio)return null
  const pid=project.id
  const shares=model.all('disclosures').filter(s=>[s.data.source_project_id,s.data.project_id].includes(pid))
  const tasks=session.portfolio.queue.filter(q=>q.project_id===pid&&q.lane==='table.difference'&&accepted(model,q.task_id))
    .flatMap(q=>model.find('tasks',q.task_id)??[]).filter(r=>!r.data.stale)
  return <>
    <Section title="记忆与检索" compact action={<Button onClick={()=>open('按项目权限检索',<Freeze pid={pid}/>)}>新建检索</Button>}>
      <Button tone="quiet" onClick={()=>open('添加项目只读成员',<Reader pid={pid}/>)}>添加只读成员</Button>
      <Entries items={[...model.within('facets',pid),...shares,...model.within('retrievals',pid).reverse()]} empty="从已接受的项目知识版本中分类，再按用途检索。"/>
    </Section>
    <Section title="技能与使用记录" compact>
      <Entries items={[...model.within('recipes',pid),...model.within('licenses',pid),...model.within('invocations',pid).reverse()]} empty="从已签收的分组复算任务提议技能。"/>
      {tasks.length>0&&<details><summary>可提议技能的任务 · {tasks.length}</summary><Entries items={tasks}/></details>}
    </Section>
  </>
}

function SkillCard({r}:{r:Skill}){
  const {model,open}=useApp()
  const d=r.data,prev=model.find('recipes',d.previous_id),task=model.find('tasks',d.task_id)
  return <>
    <Info rows={[[ '签收任务',<Reference k="tasks" id={d.task_id}/>],['固定工具',d.tool],['版本',d.revision],['说明',d.description],['列映射',d.columns.join(' / ')],
      ['版本摘要',d.sha256],['检查',d.reason??'待检查'],['检查时间',date(d.checked_at)]]}/>
    {prev&&<details><summary>对比 v{prev.data.revision}</summary><Reference k="recipes" id={prev.id}/>
      <p>原说明 · {prev.data.description}</p><p>原映射 · {prev.data.columns.join(' / ')}</p></details>}
    {d.state==='pending'&&<ActionForm compact submit="隔离检查，通过后启用" build={()=>({type:'recipe.check',expected_version:r.version,payload:{recipe_id:r.id}})}>
      <small>核对原始签收结果与独立复算。失败时当前版本保持有效，检查结果请看上方记录。</small></ActionForm>}
    {d.state==='active'&&<>
      <div className="actions"><Button onClick={()=>open('单独授权技能',<Permit r={r}/>)}>新增授权</Button>
        {task&&<Button onClick={()=>open('提议新版本',<Propose task={task} prev={r}/>)}>提议新版</Button>}</div>
      {prev&&<ActionForm compact danger submit={'回退至 v'+prev.data.revision} build={()=>({type:'recipe.rollback',expected_version:r.version,payload:{recipe_id:r.id}})}>
        <small>恢复上一版本及其仍有效的授权。</small></ActionForm>}
    </>}
    <h3>授权与调用者</h3>
    <Entries items={[...model.all('licenses'),...model.all('invocations')].filter(x=>x.data.recipe_id===r.id)}/>
  </>
}

type Reused=View<'facets'|'disclosures'|'retrievals'|'recipes'|'licenses'|'invocations'>
export function ReuseDetail({row:r}:{row:Reused}){
  const {model,open,session,project}=useApp()
  switch(r.kind){
    case 'recipes':return <SkillCard r={r}/>
    case 'facets':{
      const d=r.data
      return <>
        <Info rows={[[ '类别',categories[d.category]],['范围',scopes[d.scope]],['条件',d.context],['来源项目',<Reference k="projects" id={d.project_id}/>],
          ['来源版本',project?.id===d.project_id?<Reference k="knowledge_versions" id={d.version_id}/>:'v'+d.revision],['摘要',d.sha256]]}/>
        {project?.id===d.project_id&&<Button onClick={()=>open('定向共享一个版本',<Share r={r}/>)}><Share2/>定向共享</Button>}
        <h3>授权与使用记录</h3>
        <Entries items={[...model.all('disclosures').filter(x=>x.data.facet_id===r.id),...model.all('retrievals').filter(x=>x.data.hits.some(h=>h.facet_id===r.id))]}/>
      </>
    }
    case 'disclosures':{
      const d=r.data
      return <>
        <Info rows={[[ '来源',<Reference k="projects" id={d.source_project_id}/>],['版本',d.source_project_id===project?.id?<Reference k="facets" id={d.facet_id}/>:short(d.facet_id)],
          ['授权项目',<Reference k="projects" id={d.project_id}/>],['身份',<Reference k="identities" id={d.identity_id}/>],['用途',d.purpose],
          ['截止',date(d.expires_at)],['收回',d.revoked_at?date(d.revoked_at):'—']]}/>
        {!d.revoked_at&&Date.parse(d.expires_at)>Date.now()&&<ActionForm compact danger submit="收回定向共享" build={()=>({type:'disclosure.revoke',expected_version:r.version,payload:{disclosure_id:r.id}})}>
          <small>引用此授权的结论将需要重新核验。其他项目授权不受影响。</small></ActionForm>}
      </>
    }
    case 'retrievals':{
      const d=r.data,s=session.portfolio?.retrievals.find(x=>x.id===r.id)
      const fresh=s?.current&&d.hits.every(h=>!h.disclosure_id||Date.parse(model.find('disclosures',h.disclosure_id)?.data.expires_at??'')>Date.now())
      return <>
        <Info rows={[[ '用途',d.purpose],['身份',<Reference k="identities" id={d.identity_id}/>],['检索',d.query],
          ['状态',fresh?'版本有效':'已失效，须重新检索'],['字节',d.used_bytes+' / '+d.limit_bytes],['摘要',d.sha256]]}/>
        <h3>命中 {d.hits.length} · 省略 {d.omitted.length} · 其他排除 {d.excluded}</h3>
        {d.hits.map(h=><div key={h.facet_id}>{!h.disclosure_id&&fresh?<Reference k="facets" id={h.facet_id}/>:'v'+h.revision+' · '+short(h.facet_id)} · {h.bytes} B
          {h.disclosure_id&&<Reference k="disclosures" id={h.disclosure_id}>授权回执</Reference>}</div>)}
        {d.omitted.map(h=><small key={h.facet_id}>{short(h.facet_id)} · {h.reason==='size'?'字节不足':'达到条目上限'}</small>)}
        <h3>引用任务</h3><Entries items={s?.task_ids.flatMap(id=>model.find('tasks',id)??[])??[]}/>
      </>
    }
    case 'licenses':{
      const d=r.data,skill=model.find('recipes',d.recipe_id)
      return <>
        <Info rows={[[ '技能',skill&&d.permission!=='revoked'?skill.data.name+' · v'+skill.data.revision:short(d.recipe_id)],
          ['说明',d.permission!=='revoked'&&skill?.data.description],['工具',d.permission!=='revoked'&&skill?.data.tool],
          ['项目',<Reference k="projects" id={d.project_id}/>],['成员',<Reference k="identities" id={d.identity_id}/>],['权限',access[d.permission]],['更新时间',date(d.at)]]}/>
        {skill&&<Button onClick={()=>open('修改技能权限',<Permit r={skill} grant={r}/>)}>修改权限</Button>}
        {skill?.data.state==='active'&&d.permission==='execute'&&<Button onClick={()=>open('使用授权版本',<Invoke grant={r}/>)}>运行此版本</Button>}
        <Entries items={model.all('invocations').filter(x=>x.data.license_id===r.id)} empty="暂无调用"/>
      </>
    }
    case 'invocations':{
      const d=r.data
      return <Info rows={[[ '结果',d.summary],['授权',<Reference k="licenses" id={d.license_id}/>],['输入',<Reference k="artifacts" id={d.source_id}/>],
        ['版本','v'+d.revision],['指纹',d.sha256],['时间',date(d.at)],['结果摘要',d.result_hash]]}/>
    }
  }
}
