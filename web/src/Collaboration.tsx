
import {useEffect,useState,type CSSProperties,type ReactNode} from 'react'
import {ArrowUpRight,BookOpen,ChevronRight,Cpu,FolderKanban,Layers,Maximize2,Minimize2,Pause,Play,Users,Zap} from 'lucide-react'
import type {Resource,View} from './contract.generated'
import {useApp,Button} from './ui'
import {label,title,type Model} from './model'
import './collaboration.css'

const shades=['#70dfbf','#84b9ff','#b6a1fe','#f0bc7e','#ed99b4']
function index(id:string) { return [...id].reduce((n,c)=>(n*31+c.charCodeAt(0))%65521,0) }
const hue=(id:string)=>shades[index(id)%shades.length]
const tone=(color:string)=>({'--node':color} as CSSProperties)
type Row=View<'projects'>
type Person=View<'identities'>
type Agent=View<'agents'>
type Point={x:number,y:number}

/** Stable geometric portraits carry no authority or online status. */
function Portrait({id}:{id:string}){
  const seed=index(id)
  const n=8+seed%6
  return <svg className="rosette" viewBox="-20 -20 40 40" aria-hidden="true">
    {Array.from({length:n},(_,i)=><ellipse key={i} cy={seed%2===0?-7:-10} rx={3+seed%4} ry={seed%2===0?10:7} transform={`rotate(${360*i/n})`} fill={seed%3?'none':'currentColor'} fillOpacity=".36"/>)}
    <circle r={2+seed%3} fill="currentColor"/>
  </svg>
}

function layout(model:Model,projects:Row[],expanded:boolean){
  const people=model.all('identities'),chief=people.find(p=>p.data.coordinator)
  const spaces=model.all('spaces')
  const delegated=new Set(model.all('intakes').filter(i=>i.data.state==='applied'&&i.data.identity_id===chief?.id)
    .map(i=>i.data.project_id))
  const bySpace=new Map<string,Row[]>()
  for(const p of projects){
    const id=model.find('missions',p.data.mission_id)?.data.space_id??''
    bySpace.set(id,[...bySpace.get(id)??[],p])
  }
  const members=model.all('agents')
  const tags=(p:Row,agents:Agent[])=>{
    const skills=new Set(agents.flatMap(a=>model.find('agent_specs',a.data.current_spec_id)?.data.spec.skill_ids??[]))
    return [...model.within('knowledge',p.id),...model.all('capabilities').filter(c=>skills.has(c.id))]
  }
  const groups=[...bySpace].map(([id,list])=>({
    space:model.find('spaces',id),
    rows:list.map(p=>{
      const agents=members.filter(a=>a.data.home_project_id===p.id)
      const marks=tags(p,agents)
      const size=Math.max(122,agents.length*83,marks.length*48)
      return {p,agents,marks,size}
    })
  }))
  const cols=[
    ...(chief?['总协调者']:[]),...(spaces.length?['空间 · 负责人']:[]),'项目',
    ...(groups.some(g=>g.rows.some(r=>r.agents.length))?['团队成员']:[]),
    ...(groups.some(g=>g.rows.some(r=>r.marks.length))?['知识 / 技能']:[]),
  ]
  const col=(name:string)=>cols.length===5?[76,248,481,708,905][cols.indexOf(name)]:1000*(cols.indexOf(name)+.5)/cols.length
  const spaceHeight=(g:typeof groups[number])=>g.rows.reduce((n,r)=>n+r.size,0)
  const sum=groups.reduce((n,g)=>n+spaceHeight(g),0)
  const height=Math.max(expanded?620:388,sum)
  const scale=height/sum
  const nodes:{item:Resource,at:Point,project?:Row,caption:string,person?:Person}[]=[]
  const edges:{a:Point,b:Point,color:string,dash:boolean,project?:Row}[]=[]
  const edge=(a:Point,b:Point,color:string,project?:Row,dash=false)=>edges.push({a,b,color,project,dash})
  const center={x:col('总协调者'),y:height/2}
  if(chief)nodes.push({item:chief,at:center,caption:model.name('identities',chief.id),person:chief})
  let top=0
  for(const group of groups){
    const space=group.space
    const anchor={x:col('空间 · 负责人'),y:top+spaceHeight(group)*scale/2}
    if(space){
      const person=model.find('identities',space.data.contact_id)
      const caption=space.data.name+(person?' · '+model.name('identities',person.id):'')
      nodes.push({item:space,at:anchor,caption,person})
      if(chief&&(chief.id===space.data.contact_id||group.rows.some(({p})=>delegated.has(p.id))))edge(center,anchor,hue(space.id))
    }
    for(const {p,agents,marks,size} of group.rows){
      const project={x:col('项目'),y:top+size*scale/2}
      nodes.push({item:p,at:project,project:p,caption:p.data.name})
      if(space)edge(anchor,project,hue(p.id),p)
      const agentPoints=new Map<string,Point>()
      agents.forEach((a,i)=>{
        const at={x:col('团队成员'),y:top+size*scale*(i+.5)/agents.length}
        const link=model.all('participations').find(x=>x.data.agent_id===a.id&&x.data.state==='active'&&x.data.project_id===p.id)
        const person=model.find('identities',link?.data.identity_id)
        nodes.push({item:a,at,project:p,person,caption:person?model.name('identities',person.id):a.data.name})
        agentPoints.set(a.id,at)
        edge(project,at,hue(p.id),p)
      })
      marks.forEach((m,i)=>{
        const at={x:col('知识 / 技能'),y:top+size*scale*(i+.5)/marks.length}
        const caption=m.kind==='knowledge'?'知识 · '+(m.data.accepted_revision?'v'+m.data.accepted_revision:'待核')+' · '+m.id.slice(0,4):title(m)
        nodes.push({item:m,at,project:p,caption})
        const owners=agents.filter(a=>m.kind==='knowledge'?a.id===m.data.owner_agent_id:
          model.find('agent_specs',a.data.current_spec_id)?.data.spec.skill_ids.includes(m.id))
        for(const a of owners)edge(agentPoints.get(a.id)!,at,hue(p.id),p,true)
        if(!owners.length)edge(project,at,hue(p.id),p,true)
      })
      top+=size*scale
    }
  }
  return {height,cols,col,nodes,edges}
}

function Network({projects,expanded}:{projects:Row[],expanded:boolean}){
  const {model,focus,inspect}=useApp()
  const {height,cols,col,nodes,edges}=layout(model,projects,expanded)
  const [active,setActive]=useState<string>()
  const pick=(item:Resource)=>{
    if(item.kind==='projects')focus(item.id)
    inspect(item)
  }
  return <div className="network-scroll" tabIndex={0} role="region" aria-label="协作关系，使用方向键平移">
    <div className="network-plan" style={{minWidth:Math.max(600,cols.length*175),height:height+58}}>
      {cols.map(k=><span key={k} className="column-caption" style={{left:col(k)/10+'%'}}>{k}</span>)}
      <svg className="network-wires" aria-hidden="true" viewBox={`0 0 1000 ${height}`} preserveAspectRatio="none">
        {edges.map(({a,b,color,dash,project},i)=>{
          const x=(a.x+b.x)/2
          return <path key={i} d={`M${a.x} ${a.y} C${x} ${a.y},${x} ${b.y},${b.x} ${b.y}`} stroke={color} vectorEffect="non-scaling-stroke"
            strokeDasharray={dash?'2 5':undefined} className={project&&active===project.id?'highlight':undefined}/>
        })}
      </svg>
      {nodes.map(({item:r,at,caption,project:p,person},i)=>{
        const color=hue(p?.id??r.id)
        const where={left:at.x/10+'%',top:at.y+39,...tone(r.kind==='identities'?shades[0]:color)}
        const mark=r.kind==='knowledge'||r.kind==='capabilities'
        const current=r.kind==='agents'&&r.data.busy
        const descriptor=r.kind==='projects'?'项目':r.kind==='spaces'?'空间':r.kind==='agents'?'执行身份':r.kind==='identities'?'总协调者':mark?'条目':'成员'
        const name=descriptor+' · '+caption+(r.kind==='agents'?' · '+r.data.name+' · '+(current?'执行中':label(r.data.state)):'')
        const on=()=>setActive(p?.id),off=()=>setActive(undefined)
        return <button key={(p?.id??'')+r.id+i} style={where} className={'net-node '+r.kind+(current?' working':'')}
          title={name} aria-label={name} onClick={()=>pick(r.kind==='spaces'&&person?person:r)}
          onFocus={on} onBlur={off} onMouseEnter={on} onMouseLeave={off}>
          {r.kind==='projects'?<><span><FolderKanban/>{r.data.state==='active'?'进行中':label(r.data.state)}<ChevronRight/></span><b>{caption}</b></>:
          mark?<>{r.kind==='knowledge'?<BookOpen/>:<Zap/>}<span>{caption}</span></>:
          <><span className="net-orb">{r.kind==='spaces'&&!person?<Layers/>:<Portrait id={person?.id??r.id}/>}</span>
            <span className="node-caption">{caption}</span></>}
        </button>
      })}
    </div>
  </div>
}

function FirstContacts(){
  const {model,inspect}=useApp()
  const people=[...model.all('identities')].sort((a,b)=>Number(b.data.coordinator)-Number(a.data.coordinator))
  return <div className="first-network">
    {people.length?<div className="first-orbits">{people.slice(0,7).map(p=>
      <button key={p.id} title={p.data.role} style={tone(p.data.coordinator?shades[0]:hue(p.id))}
        className={p.data.coordinator?'chief':''} onClick={()=>inspect(p)} aria-label={'打开身份卡 · '+model.name('identities',p.id)}>
        <span className="net-orb"><Portrait id={p.id}/></span><b>{model.name('identities',p.id)}</b><small>{p.data.coordinator?'总协调者':p.data.role}</small>
      </button>)}</div>:<span className="net-orb empty-orbit" style={tone(shades[0])}><Portrait id="closure"/></span>}
    <h2>{people.length?'准备接收第一份委托':'从一个目标开始'}</h2>
    <p className="muted">{people.length?'点击身份卡发起对话，或直接手工拟案。立项后可在这里查看各项目的协作关系。':'可以先写手工方案，或创建长期身份与智能体对话。批准方案后，项目和团队会出现在这里。'}</p>
  </div>
}

function Monitor({projects}:{projects:Row[]}){
  const {model,go}=useApp()
  const open=projects.filter(p=>p.data.state==='active')
  const active=new Set(model.all('runs').filter(r=>r.data.state==='running'&&r.data.agent_id).map(r=>{
    const link=model.all('participations').find(p=>p.data.agent_id===r.data.agent_id&&p.data.state==='active')
    return link?.data.identity_id??r.data.agent_id!
  }))
  const day=new Date().toDateString()
  const turns=model.all('turns').filter(t=>t.data.dispatched&&new Date(t.data.started_at).toDateString()===day)
  const known=turns.filter(t=>t.data.input_tokens!==null&&t.data.output_tokens!==null)
  const total=known.reduce((n,t)=>n+t.data.input_tokens!+t.data.output_tokens!,0)
  return <section className="net-summary">
    <div className="split"><h2>运行监控</h2><button className="link" onClick={()=>go('运行')}>查看运行面板<ArrowUpRight/></button></div>
    <div className="network-metrics">
      <button onClick={()=>go('空间')}><span><FolderKanban/>进行中项目<ArrowUpRight/></span><b>{open.length}</b>
        <span className="color-bars">{open.map(p=><i key={p.id} style={{background:hue(p.id)}}/>)}</span><small>全部 {projects.length} 个项目</small></button>
      <button onClick={()=>go('设置')}><span><Cpu/>今日网关 Token<ArrowUpRight/></span>
        <b>{!known.length&&turns.length?'未计量':total.toLocaleString()}</b><small>本地时间 · {turns.length} 次调用{turns.length>known.length?' · '+(turns.length-known.length)+' 次用量未知':''}</small></button>
      <button onClick={()=>go('智能体')}><span><Users/>执行中 Agent<ArrowUpRight/></span><b>{active.size}</b>
        {active.size?<span className="orb-list">{[...active].slice(0,12).map(id=><i key={id} style={tone(hue(id))}><Portrait id={id}/></i>)}</span>:<small>当前没有执行中任务</small>}</button>
    </div>
  </section>
}

export function Collaboration({actions}:{actions?:ReactNode}){
  const {model}=useApp()
  const projects=model.all('projects').slice().sort((a,b)=>Number(b.data.state==='active')-Number(a.data.state==='active'))
  const [still,setStill]=useState(()=>matchMedia('(prefers-reduced-motion: reduce)').matches)
  const [expanded,setExpanded]=useState(false)
  useEffect(()=>{
    if(!expanded)return
    const close=(e:KeyboardEvent)=>{if(e.key==='Escape')setExpanded(false)}
    window.addEventListener('keydown',close)
    return ()=>window.removeEventListener('keydown',close)
  },[expanded])
  return <div className="cooperation">
    <section className={'collaboration'+(still?' still':'')+(expanded?' expanded':'')} aria-label="全局协作图">
      <header className="net-tools">
        <div className="actions">{actions}</div>
        <div className="actions">
          {projects.length>0&&<Button tone="icon" aria-label={still?'播放关系动画':'暂停关系动画'} onClick={()=>setStill(!still)}>{still?<Play/>:<Pause/>}</Button>}
          <Button tone="icon" aria-label={expanded?'还原画布':'展开画布'} onClick={()=>setExpanded(!expanded)}>{expanded?<Minimize2/>:<Maximize2/>}</Button>
        </div>
      </header>
      {projects.length?<Network projects={projects} expanded={expanded}/>:<FirstContacts/>}
      {!!projects.length&&<div className="net-key"><small>实线 · 接收委托、空间归属与执行成员</small><small>虚线 · 知识归属或规格技能</small></div>}
    </section>
    <Monitor projects={projects}/>
  </div>
}
