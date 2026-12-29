import { useEffect, useMemo, useState, useSyncExternalStore } from 'react'
import type { ReactNode } from 'react'
import { ArrowRight, BookOpen, Bot, CheckCircle2, ChevronDown, ChevronRight, CircleAlert, Command, FolderKanban, Gauge, LockKeyhole, MonitorCheck, Pause, Play, Radio, RefreshCw, Search, Settings2, SquareActivity, Workflow, X } from 'lucide-react'
import { createRoot } from 'react-dom/client'
import { contractVersion, type Resource } from './contract.generated'
import { Workspace, type SessionState } from './store'
import { Model, names, pages, title, type Page } from './model'
import { Button, Context, Entry, ErrorNotice, Modal, useApp } from './ui'
import { Control } from './forms'
import { Agents, Home, Knowledge, Runs, Settings, Spaces } from './pages'
import { ResumeChat } from './Chat'
import { Inspector } from './Inspector'
import './styles.css'

const workspace = new Workspace()
const screens = { 首页:Home, 空间:Spaces, 智能体:Agents, 运行:Runs, 知识:Knowledge, 设置:Settings }
const icons = [Gauge, FolderKanban, SquareActivity, Bot, BookOpen, Settings2]
function Brand() {
  return <div className="brand">
    <svg viewBox="0 0 36 36" width="34" height="34" fill="none" aria-hidden="true">
      <path d="M29.5 9A15 15 0 1 0 30 26" stroke="currentColor" strokeWidth="5" strokeLinecap="round"/>
      <path d="M18 10a8 8 0 1 0 8 8" stroke="currentColor" strokeWidth="4" strokeLinecap="round"/>
      <circle cx="18" cy="18" r="2.4" fill="currentColor"/>
    </svg>
    CLOSURE
  </div>
}

function Pair({session}:{session:SessionState}) {
  const busy=['checking','syncing'].includes(session.state)
  const launcher=location.port==='8644'?'scripts/m4':location.port==='8643'?'scripts/m3':'scripts/closure'
  return <div className="pair-page">
    <header><Brand/><span className="env"><MonitorCheck/> LOCAL · {contractVersion}</span></header>
    <main className="pair-panel">
      <div className="pair-art" aria-hidden="true">
        <svg viewBox="0 0 420 520" fill="none">
          <g stroke="#acd6bd" strokeWidth="1">
            {Array.from({length:26},(_,i)=><ellipse key={i} cx="182" cy="242" rx={115+i*5} ry={67+i*3}
              opacity={.25+.02*i} transform={`rotate(${i*4-28},182,242)`}/>)}
          </g>
          <g fill="#e4f3de"><circle cx="45" cy="167" r="5"/><circle cx="318" cy="299" r="6"/><circle cx="196" cy="386" r="3"/></g>
        </svg>
        <div className="plate"><span>01 / WORKSPACE</span><span>●</span></div>
        <p>一个目标，一条可复查的执行记录。</p>
      </div>
      <form className="pair-form" autoComplete="off" onSubmit={e=>{
        e.preventDefault()
        const token=String(new FormData(e.currentTarget).get('token')??'').trim()
        e.currentTarget.reset()
        if(token)void workspace.connect(token)
      }}>
        <span className="pair-lock"><LockKeyhole/></span>
        <h1>{busy?'连接本地工作台':'配对工作台'}</h1>
        <p>{busy?'正在验证会话并读取一致视图。':'输入本机生成的一次性配对码，连接当前浏览器。'}</p>
        {!busy&&<>
          <label className="field"><span>一次性配对码</span>
            <input name="token" type="password" autoComplete="off" spellCheck={false} required minLength={32} maxLength={4096} placeholder="粘贴配对码"/>
          </label>
          <Button type="submit" tone="primary">连接工作台<ArrowRight/></Button>
          <small>在启动当前实例的项目目录另开终端，运行 <code>{launcher} issue</code> 获取新码。自定义实例需使用相同的环境配置。请勿分享配对码。</small>
        </>}
        <ErrorNotice error={session.error}/>
        {session.state==='offline'&&<Button onClick={()=>void workspace.connect()}>重新连接</Button>}
      </form>
    </main>
    <footer>仅限本机 · 配对后查看运行环境</footer>
  </div>
}
function Finder(){
  const {model,close,inspect}=useApp()
  const [q,set]=useState('')
  const rows=model.data.filter(r=>(title(r)+r.id+names[r.kind]).toLowerCase().includes(q.toLowerCase())).slice(0,40)
  return <>
    <input autoFocus type="search" placeholder="搜索名称、类型或 ID" value={q} onChange={e=>set(e.target.value)} aria-label="搜索资源"/>
    <div className="entries">{rows.map(r=><Entry key={r.kind+r.id} item={r} heading={r.kind==='identities'?model.name(r.kind,r.id):title(r)} onClick={()=>{close();inspect(r)}}/>)}</div>
    {!rows.length&&<p className="muted">未找到可见资源</p>}
  </>
}

type Target=Pick<Resource,'id'|'kind'>
type DialogState={title:string,content:ReactNode,wide?:boolean}
function Desktop({session}:{session:SessionState}){
  const model=useMemo(()=>new Model(session.data),[session.data])
  const [page,setPage]=useState<Page>('首页')
  const [projectId,setProject]=useState<string>()
  const [modal,setModal]=useState<DialogState>()
  const [stack,setStack]=useState<Target[]>([])
  const [notice,setNotice]=useState<{text:string,warning?:boolean}>()
  const projects=model.all('projects')
  const project=model.find('projects',projectId)??projects.find(p=>p.data.state==='active')??projects[0]
  const mission=model.find('missions',project?.data.mission_id)
  const system=model.control
  const paused=system?.data.paused
  const stale=session.state!=='ready'
  // Expiry need not produce a server event. Re-render open views on the next
  // deadline, including views left open while a tab was in the background.
  const [clock,setClock]=useState(0)
  useEffect(()=>{
    const now=Date.now()
    let next=Infinity
    for(const row of model.all('knowledge_versions'))for(const share of row.data.shares){
      if(!share.revoked_at&&share.expires_at&&Date.parse(share.expires_at)>now)
        next=Math.min(next,Date.parse(share.expires_at))
    }
    for(const row of model.all('disclosures')){
      if(!row.data.revoked_at&&Date.parse(row.data.expires_at)>now)next=Math.min(next,Date.parse(row.data.expires_at))
    }
    for(const row of model.all('approvals')){
      const end=Date.parse(row.data.object.expires_at)
      if(row.data.status==='pending'&&end>now)next=Math.min(next,end)
    }
    for(const row of [...model.all('proposals'),...model.all('connections'),...model.all('model_accounts')]){
      const end=Date.parse(row.kind==='proposals'?row.data.expires_at:row.data.expires)
      if(end>now)next=Math.min(end,next)
    }
    const update=()=>setClock(c=>c+1)
    const timer=Number.isFinite(next)?window.setTimeout(update,Math.min(2147483647,next-now)):undefined
    document.addEventListener('visibilitychange',update)
    return ()=>{window.clearTimeout(timer);document.removeEventListener('visibilitychange',update)}
  },[model,clock])
  const selected=stack.at(-1)
  const current=selected&&model.find(selected.kind,selected.id)
  const item=page==='知识'&&current?.kind==='knowledge_versions'&&!model.visibleIn(current,project?.id)
    ?undefined:current
  const open=(title:string,content:ReactNode,wide?:boolean)=>{setNotice(undefined);setModal({title,content,wide})}
  const close=()=>{
    if(location.hash.startsWith('#chat/'))window.history.replaceState(null,'',location.pathname+location.search)
    setModal(undefined)
  }
  const go=(next:Page)=>{setPage(next);setStack([]);window.scrollTo(0,0)}
  const focus=(id:string)=>{setProject(id);setStack([])}
  const notify=(text:string,warning?:boolean)=>setNotice({text,warning})
  const inspect=(resource?:Resource)=>{
    if(!resource)return setStack([])
    const {kind,id}=resource
    setStack(s=>s.at(-1)?.id===id&&s.at(-1)?.kind===kind?s:[...s.slice(-9),{kind,id}])
  }
  useEffect(()=>{
    if(!notice)return
    const timer=window.setTimeout(()=>setNotice(undefined),4200)
    return ()=>clearTimeout(timer)
  },[notice])
  useEffect(()=>{
    const handle=(e:KeyboardEvent)=>{
      if(modal)return
      if(e.key==='Escape')setStack([])
      if((e.metaKey||e.ctrlKey)&&e.key.toLowerCase()==='k'){e.preventDefault();open('查找资源',<Finder/>)}
    }
    window.addEventListener('keydown',handle)
    return ()=>window.removeEventListener('keydown',handle)
  },[modal])
  const PageView=screens[page]
  return <Context.Provider value={{workspace,session,model,page,project,mission,go,focus,inspect,open,close,notify}}>
    <div className={system?.data.m4?'shell m3 m4':system?.data.phase==='M3'?'shell m3':'shell'}>
      <nav aria-label="工作台导航">
        <Brand/>
        <button className="quick-find" onClick={()=>open('查找资源',<Finder/>)}><Search/>查找资源<kbd><Command/> K</kbd></button>
        <div className="nav-label">工作区</div>
        {pages.map((name,index)=>{
          const Icon=icons[index]
          return <button key={name} aria-current={page===name?'page':undefined} onClick={()=>go(name)}><Icon/>{system?.data.phase==='M3'?({'空间':'Space','知识':'Knowledge','智能体':'Agents'} as Record<string,string>)[name]??name:name}</button>
        })}
        <div className="nav-footer"><MonitorCheck/><div><strong>本地工作台</strong><small>契约 {contractVersion}</small></div></div>
      </nav>
      <div className="desk">
        <header className="bar">
          {system?.data.m4&&page==='首页'&&<h1 className="global-title"><Workflow/>全局协作</h1>}
          <div className="project-select"><FolderKanban/><select value={project?.id??''} disabled={!project} onChange={e=>focus(e.target.value)} aria-label="切换项目">
            {!projects.length&&<option value="">尚无项目</option>}
            {projects.map(p=><option key={p.id} value={p.id}>{p.data.name}</option>)}
          </select><ChevronDown/></div>
          {(!system?.data.m4||page!=='首页')&&<><ChevronRight className="crumb"/><span className="crumb">{page}</span></>}
          <div className="bar-right">
            <span className="env"><Radio/>{session.portfolio?'M6 · 本地工作台':system?.data.m4?'M4 · 本地工作台':system?.data.phase==='M3'?'M3 · 定时与恢复':system?.data.phase==='M2'?'M2 · 受控接入':system?.data.live_effects?'真实模式':'模拟模式'}</span>
            <span className={`status ${stale?'down':''}`}>{stale?'数据陈旧':session.connected?'已同步':'同步中'}</span>
            <Button tone="icon" aria-label="刷新视图" onClick={()=>void workspace.refresh()}><RefreshCw/></Button>
            <Button className="control" disabled={!system || paused&&stale}
              onClick={()=>system&&open(paused?'恢复调度':'全局暂停',<Control system={system}/>)}>
              {paused?<Play/>:<Pause/>}{paused?'恢复调度':'全局暂停'}</Button>
          </div>
        </header>
        {paused&&<div role="status" className="notice warning"><Pause/>全局已暂停 · {system?.data.reason} · 控制 v{system?.version}</div>}
        {stale&&<div role="alert" className="notice error"><CircleAlert/>{session.error} 数据可能陈旧，已限制提交。</div>}
        <div className={`area ${item?'with-inspector':''}`}>
          <main className="workspace" key={page+(system?.data.m4&&page==='首页'?'':project?.id??'')}><PageView/></main>
          {item&&<Inspector row={item} back={stack.length>1?()=>setStack(s=>s.slice(0,-1)):undefined}/>}
        </div>
      </div>
    </div>
    {system?.data.m4&&<ResumeChat/>}
    {modal&&<Modal title={modal.title} wide={modal.wide}>{modal.content}</Modal>}
    {notice&&<div role="status" className="toast"><CheckCircle2/>{notice.text}<Button tone="icon" aria-label="关闭提示" onClick={()=>setNotice(undefined)}><X/></Button></div>}
  </Context.Provider>
}
function App(){
  const session=useSyncExternalStore(workspace.subscribe,workspace.get)
  useEffect(()=>{void workspace.connect();return ()=>workspace.stop()},[])
  if(!session.data.length)return <Pair session={session}/>
  return <Desktop key={session.version} session={session}/>
}
createRoot(document.getElementById('root')!).render(<App/>)
