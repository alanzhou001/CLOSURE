import { useEffect, useState } from 'react'
import { ArrowUpRight, Compass, Pencil, UserRoundPlus, UsersRound } from 'lucide-react'
import type { View } from './contract.generated'
import { explain } from './api'
import { ActionForm, Button, Entry, Field, Info, Pill, Section, str, useApp } from './ui'
import { short } from './model'
import { Launch } from './Intakes'
import { Talk } from './Chat'
import { Routes } from './Connections'
import './directory.css'

type Person=View<'identities'>
type Link=View<'participations'>

function EditPerson({person}:{person?:Person}) {
  const {model}=useApp()
  const seat=model.all('identities').find(a=>a.data.coordinator&&a.id!==person?.id)
  return <ActionForm submit="保存身份" build={data=>{
    const profile={name:str(data,'name'),role:str(data,'role'),coordinator:data.has('chief')}
    if(!profile.name||!profile.role)throw Error('请填写显示名称和职责。')
    return person?{type:'identity.revise',expected_version:person.version,payload:{identity_id:person.id,...profile}}
      :{type:'identity.create',expected_version:null,payload:profile}
  }}>
    <Field name="显示名称"><input name="name" maxLength={240} defaultValue={person?.data.name} required/></Field>
    <Field name="职责" hint="用于识别这位成员，项目执行权限需单独授予。">
      <textarea name="role" rows={3} maxLength={600} defaultValue={person?.data.role} required/></Field>
    <label className="check"><input name="chief" type="checkbox" defaultChecked={person?.data.coordinator} disabled={!!seat}/>总协调者</label>
    <small>{seat?'由 '+seat.data.name+' 担任。交接前需先解除原席位。':'可直接交办给总协调者。这个席位没有额外读写权限。'}</small>
  </ActionForm>
}

export function Directory({home=false}:{home?:boolean}){
  const {model,open,inspect}=useApp()
  const people=[...model.all('identities')].sort((a,b)=>Number(b.data.coordinator)-Number(a.data.coordinator))
  const add=<Button tone={people.length?'':'primary'} onClick={()=>open('新建长期身份',<EditPerson/>)}><UserRoundPlus/>新建长期身份</Button>
  return <Section title={home?'联系智能体':'长期身份'} action={add} className="contacts" compact>
    {people.length?<div className="people">
      {people.map(p=><div className="person" key={p.id}>
        <button type="button" className="profile" aria-label={'查看'+model.name('identities',p.id)+'的身份'} onClick={()=>inspect(p)}>
          <span className={'portrait'+(p.data.coordinator?' chief':'')}>{Array.from(p.data.name.trim())[0]}</span>
          <span><b>{p.data.name}</b>{p.data.coordinator&&<small className="chief-tag"><Compass/>总协调者</small>}
            {model.name('identities',p.id)!==p.data.name&&<small className="mono identity-key" title={p.id}>{short(p.id)}</small>}
            <small>{p.data.role}</small></span><ArrowUpRight/>
        </button>
        <Talk person={p} compact/>
      </div>)}
    </div>:<div className="contact-start"><span className="portrait chief"><UsersRound/></span>
      <div><h3>先找一位长期合作者</h3><p>创建总协调者或指定成员。尚未立项也可以联系他们。</p></div></div>}
  </Section>
}

export function SpaceContact({space}:{space:View<'spaces'>}){
  const {model,open,inspect}=useApp()
  const current=model.find('identities',space.data.contact_id)
  const active=space.data.state==='active'
  return <div className="stack">
    <Info rows={[[ '空间接收人', current?<button className="link" onClick={()=>inspect(current)}>{model.name('identities',current.id)}</button>:'未指定' ]]}/>
    <div className="actions">
      <Button disabled={!active} onClick={()=>open('指定接收人',<ActionForm submit="保存接收人" build={f=>({
        type:'space.contact',expected_version:space.version,payload:{space_id:space.id,identity_id:str(f,'person')||null},
      })}>
        <Field name="空间接收人" hint="可直接沟通。项目中的执行权限保持原样。">
          <select name="person" defaultValue={current?.id??''}><option value="">不指定</option>
            {model.all('identities').map(p=><option key={p.id} value={p.id}>{p.data.name} · {short(p.id)}</option>)}</select>
        </Field>
      </ActionForm>)}>指定接收人</Button>
      <Talk spaceId={space.id} person={current} disabled={!active}/>
      {active&&<Launch text="在此空间拟案" initial={{space:space.id}}/>}
    </div>
    {!current&&<small>指定接收人后可直接交办，也可以手工创建目标。</small>}
  </div>
}

function Membership({link}:{link:Link}){
  const {workspace,model,open,inspect,session}=useApp()
  const [count,setCount]=useState<string>()
  const {identity_id,agent_id,project_id,state}=link.data
  useEffect(()=>{
    if(state!=='active'||session.state!=='ready')return
    let active=true
    void workspace.api.materials(identity_id,project_id).then(r=>{
      if(active)setCount('可引用 '+r.versions.length+' 个项目知识版本')
    }).catch(e=>{if(active)setCount(explain(e))})
    return ()=>{active=false}
  },[state,identity_id,project_id,workspace,session.state,session.cursor])
  return <div className="membership">
    <div className="split"><b>{model.name('projects',project_id)}</b><Pill state={state}/></div>
    <button className="link" onClick={()=>inspect(model.find('agents',agent_id))}>执行身份 · {model.name('agents',agent_id)}</button>
    {state==='active'&&<>
      <small>{session.state==='ready'?count:'正在同步'}</small>
      <Button tone="quiet" onClick={()=>open('撤销项目参与',<ActionForm danger submit="确认撤销参与"
        build={()=>({type:'participation.revoke',expected_version:link.version,payload:{participation_id:link.id}})}>
        <p>停止 {model.name('agents',agent_id)} 在 {model.name('projects',project_id)} 的工作并撤销访问。此执行身份不能再绑定，历史保留。其他项目不受影响。</p>
      </ActionForm>)}>撤销参与</Button>
    </>}
  </div>
}

export function PersonDetail({person}:{person:Person}){
  const {model,open}=useApp()
  const links=model.all('participations').filter(x=>x.data.identity_id===person.id)
  const free=model.all('agents').filter(a=>!a.data.parent_id&&a.data.state!=='archived'&&!model.find('participations',a.id)
    &&!links.some(l=>l.data.state==='active'&&l.data.project_id===a.data.home_project_id))
  return <>
    <Info rows={[[ '身份类型',person.data.coordinator?'总协调者':'指定成员' ],['职责',person.data.role]]}/>
    <div className="actions">
      <Talk person={person}/>
      <Launch text="交由此人拟案" initial={{person:person.id}}/>
      <Button onClick={()=>open('编辑身份',<EditPerson person={person}/>)}><Pencil/>编辑身份</Button>
    </div>
    <Routes person={person}/>
    <div className="split"><h3>项目参与</h3>
      <Button disabled={!free.length} onClick={()=>open('绑定项目执行身份',<ActionForm submit="确认绑定" build={f=>{
        const a=free.find(r=>r.id===str(f,'agent'))!
        return {type:'participation.bind',expected_version:a.version,payload:{identity_id:person.id,project_id:a.data.home_project_id,agent_id:a.id}}
      }}>
        <Field name="项目与执行身份" hint="仅建立关联，不复制权限、额度或私聊。">
          <select name="agent" required>{free.map(a=><option value={a.id} key={a.id}>{model.name('projects',a.data.home_project_id)} · {a.data.name} · {short(a.id)}</option>)}</select>
        </Field>
      </ActionForm>)}>绑定执行身份</Button>
    </div>
    {!links.length&&<small>尚未参与项目。项目创建后，可绑定独立的执行身份。</small>}
    {links.map(l=><Membership key={l.id} link={l}/>)}
  </>
}

export function MemberLink({agent}:{agent:View<'agents'>}){
  const {model}=useApp()
  const link=model.find('participations',agent.id)
  const person=model.find('identities',link?.data.identity_id)
  return person&&link?<Entry item={person} heading={model.name('identities',person.id)} note="长期身份" extra={<Pill state={link.data.state}/>}/>:null
}
