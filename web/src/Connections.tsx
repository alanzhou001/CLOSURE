import {useEffect, useState} from 'react'
import {Cable, Plus, Radio} from 'lucide-react'
import {ModelSettings, Configure, vendor} from './ModelSettings'
import type {DialogueGateway, ModelDirectory, View} from './contract.generated'
import {explain} from './api'
import {date, label, short, type Model} from './model'
import {ActionForm, Button, Entry, ErrorNotice, Field, Fields, Info, Options, Pill, Section, number, str, useApp} from './ui'
import './connections.css'

type Gate=Extract<DialogueGateway,{enabled:true}>
type Link=View<'connections'>
type Turn=View<'turns'>
type Directory=Extract<ModelDirectory,{managed:true}>
export const price=(value:number)=>'$'+(value/1_000_000).toFixed(6).replace(/0{1,3}$/,'')
const purpose=(scope:Gate['scope'])=>scope==='public-test'?'仅限公开验收样例':'所有者私聊'
const usageScope=(d:Link['data'])=>d.managed?'所有者私聊、拟案和逐案授权的执行':purpose(d.usage_scope)
export const activeTurn=(t:Turn)=>['queued','running'].includes(t.data.state)
export function useGateway(){
  const {session,workspace,model}=useApp()
  const [catalog,setCatalog]=useState<DialogueGateway>()
  const [directory,setDirectory]=useState<Directory>()
  const [refreshKey,bump]=useState(0)
  const [error,setError]=useState('')
  const marker=[...model.all('turns'),...model.all('model_accounts'),...model.all('connections'),...model.all('applications')].map(t=>t.version).join(',')
  useEffect(()=>{
    if(session.state!=='ready')return
    let current=true
    let serial=0
    const read=()=>{
      const latest=++serial
      void workspace.api.models().then(async result=>{
        const legacy=result.managed?undefined:await workspace.api.gateway()
        if(current&&serial===latest){
          setDirectory(result.managed?result:undefined)
          setCatalog(legacy)
          setError('')
        }
      }).catch(e=>{if(current&&serial===latest){setError(explain(e));setCatalog(undefined);setDirectory(undefined)}})
    }
    read()
    const timer=window.setInterval(read,30_000)
    return ()=>{current=false;window.clearInterval(timer)}
  },[workspace,session.state,marker,refreshKey])
  return {gate:catalog?.enabled&&session.state==='ready'?catalog:undefined,error,loading:!error&&!catalog&&!directory,
    directory:session.state==='ready'?directory:undefined,refresh:()=>bump(n=>n+1)}
}
export function allowance(model:Model,c:Link,gate?:Gate,directory?:Directory){
  const d=c.data
  if(directory&&d.managed){
    const account=model.all('model_accounts')[0]?.data
    const counter=directory.connections.find(v=>v.connection_id===c.id)
    const used=counter?.calls??0,reserved=counter?.committed_micro_usd??0
    const available=!!counter?.usable&&!!account?.enabled&&d.enabled&&Date.parse(account.expires)>Date.now()&&Date.parse(d.expires)>Date.now()
    const remaining=available?Math.max(0,Math.min(account.max_calls-directory.calls-(directory.held_calls??0),
      d.max_calls-used-(counter?.held_calls??0),
      Math.floor((account.max_micro_usd-directory.committed_micro_usd-(directory.held_micro_usd??0))/(d.ceiling_micro_usd??5000)),
      Math.floor((d.max_micro_usd-reserved-(counter?.held_micro_usd??0))/(d.ceiling_micro_usd??5000)))):0
    return {reserved,used,remaining,available}
  }
  const calls=model.all('turns').filter(t=>t.data.connection_id===c.id&&t.data.dispatched)
  const reserved=calls.reduce((sum,t)=>sum+t.data.ceiling_micro_usd,0)
  const available=!!gate&&d.enabled&&gate.policy===d.policy&&Date.parse(d.expires)>Date.now()
  const remaining=available?Math.max(0,Math.min(gate.max_calls-gate.calls,d.max_calls-calls.length,
    Math.floor((gate.max_micro_usd-gate.committed_micro_usd)/gate.ceiling_micro_usd),
    Math.floor((d.max_micro_usd-reserved)/gate.ceiling_micro_usd))):0
  return {reserved,used:calls.length,remaining,available}
}
function Register({gate:g}:{gate:Gate}){
  return <ActionForm submit="保存连接" build={form=>({
    type:'connection.register',expected_version:null,payload:{alias:str(form,'alias'),policy:g.policy,
      max_calls:number(form,'calls'),max_micro_usd:number(form,'funds')},
  })}>
    <p>DeepSeek · {g.model} · {purpose(g.scope)}</p>
    <small>{g.endpoint} · 凭据由本机服务读取</small>
    <Field name="连接名称"><input required name="alias" autoComplete="off" placeholder="例如 研究讨论" maxLength={40}/></Field>
    <Fields>
      <Field name="次数上限"><input type="number" required min={1} max={g.max_calls} name="calls" defaultValue={g.max_calls}/></Field>
      <Field name="金额上限（微美元）" hint="每次保留 5,000 微美元"><input type="number" required min={g.ceiling_micro_usd}
        max={g.max_micro_usd} name="funds" defaultValue={g.max_micro_usd}/></Field>
    </Fields>
    <small>新连接共享账户 {g.account} 的剩余额度。保存后需手动探测一次。</small>
  </ActionForm>
}
export function ConnectionCard({c,gate,directory}:{c:Link,gate?:Gate,directory?:Directory}){
  const {model,open,inspect}=useApp()
  const d=c.data
  const {used,reserved,remaining,available}=allowance(model,c,gate,directory)
  const account=model.all("model_accounts")[0]
  const working=model.all('turns').some(t=>t.data.connection_id===c.id&&activeTurn(t))
  const state=!d.enabled?'revoked':!available?'stale':working?'running':d.verified?'active':'pending'
  return <article className="model-link" aria-label={d.alias}>
    <div className="split">
      <button className="link" onClick={()=>inspect(c)}>{d.alias}</button>
      <Pill state={state}>{state==='pending'?'待探测':state==='active'?'已验证':label(state)}</Pill>
    </div>
    <small>{d.model} · {usageScope(d)}</small>
    <div>{used} / {d.max_calls} 次 <span className="muted"> · 已占用 {price(reserved)} / {price(d.max_micro_usd)}</span></div>
    <div className="actions">
      {d.enabled&&<>
        <Button disabled={working||!remaining||model.control?.data.paused} onClick={()=>open('探测模型连接',<ActionForm submit="确认探测" build={()=>({
          type:'connection.probe',expected_version:c.version,payload:{connection_id:c.id,ceiling_micro_usd:d.ceiling_micro_usd??5000},
        })}>
          <p>通过 {d.alias} 向 {vendor(d.provider)} 发送一次固定的 OK 测试。此次调用最多占用 {price(d.ceiling_micro_usd??5000)}，失败也计入次数。</p>
          <small>本连接与共享账户合计还能发起 {remaining} 次。</small>
        </ActionForm>)}><Radio/>探测</Button>
        {directory&&d.managed&&account&&<Button disabled={working||!account.data.enabled||Date.parse(account.data.expires)<=Date.now()} onClick={()=>
          open('编辑模型连接',<Configure directory={directory} account={account} connection={c}/>)}>编辑</Button>}
        <Button tone="quiet" onClick={()=>open('撤销模型连接',<ActionForm danger submit="确认撤销连接"
          build={()=>({type:'connection.revoke',expected_version:c.version,payload:{connection_id:c.id}})}>
          <p>停止 {d.alias} 的在途请求并禁止再次使用。已有记录保留，身份不会自动切换到备用连接。</p>
        </ActionForm>)}>撤销</Button>
        {!remaining&&available&&<small>额度已用完</small>}
      </>}
    </div>
  </article>
}
export function Connections(){
  const {model,open}=useApp()
  const {gate:g,error,loading,directory,refresh}=useGateway()
  const links=model.all('connections')
  const calls=[...model.all('turns')].reverse()
  return <div className="stack">
    {directory?<ModelSettings directory={directory} refresh={refresh}/>:<Section title="对话账户" action={<Button tone="primary" disabled={!g} onClick={()=>g&&open('新建模型连接',<Register gate={g}/>)}><Plus/>新建连接</Button>}>
      <ErrorNotice error={error}/>
      {g?<div className="account-overview">
        <div className="stack"><h3><Cable/> DeepSeek · {g.model}</h3>
          <small>{purpose(g.scope)} · {g.endpoint}</small>
          <small>{g.account} · {g.credential_ref} · {date(g.expires)} 到期</small>
          <small>每百万 Token 输入上限 {price(g.input_price)} · 输出上限 {price(g.output_price)}</small>
        </div>
        <div className="stack"><strong>已占用 {g.calls} / {g.max_calls} 次</strong>
          <progress aria-label="账户次数使用量" value={g.calls} max={g.max_calls}/>
          <small>{price(g.committed_micro_usd)} / {price(g.max_micro_usd)} · 每次最多 {price(g.ceiling_micro_usd)}</small>
        </div>
      </div>:!error&&<p className="muted">{loading?'正在读取本机授权…':'当前未获得有效的本机授权。请先在服务端配置出域策略和凭据引用，密钥无需输入工作台。'}</p>}
      {!!links.length&&<div className="model-grid">{links.map(c=><ConnectionCard key={c.id} c={c} gate={g}/>)}</div>}
    </Section>}
    <Section title="调用回执" compact>
      {calls.length?calls.map(t=><Entry key={t.id} item={t} note={model.name('connections',t.data.connection_id)+' · '+t.data.model+' · '+(t.data.dispatched?'占用 '+price(t.data.ceiling_micro_usd):'尚未占用')}/>)
        :<div className="panel-body muted">登记连接后，可用一次公开测试验证模型。探测、对话和拟案会在这里逐次记录。</div>}
    </Section>
  </div>
}
export function ConnectionDetail({connection:c}:{connection:Link}){
  const d=c.data
  return <Info rows={[['提供商',d.provider],['模型别名',d.model],['策略声明版本',d.declared_version],['能力',d.capabilities.join(' · ')],['服务地址',d.endpoint],
    ['调用账户',d.account],['凭据引用',d.credential_ref],['适用范围',usageScope(d)],['有效期',date(d.expires)],
    ['次数上限',d.max_calls],['金额上限',price(d.max_micro_usd)],['策略摘要',d.policy]]}/>
}
export function Receipt({turn:t}:{turn:Turn}){
  const {model,inspect}=useApp()
  const d=t.data
  const connection=model.find('connections',d.connection_id)
  return <Info rows={[['连接',<button className="link" onClick={()=>inspect(connection)}>{connection?.data.alias} · v{d.connection_version}</button>],
    ['用途',d.purpose==='planning'?'委托拟案':d.purpose==='probe'?'连接探测':'私聊'],['账户',d.account],['模型',d.model],['结果',label(d.state)],['原因',d.reason],['开始',date(d.started_at)],['结束',date(d.ended_at)],
    ['输入 Token',d.input_tokens??'未知'],['输出 Token',d.output_tokens??'未知'],['额度占用',d.dispatched?price(d.ceiling_micro_usd):'尚未占用'],
    ['实际费用',d.actual_micro_usd===null?'未知，以提供商账单为准':price(d.actual_micro_usd)],['请求摘要',d.request_digest],['回执摘要',d.receipt]]}/>
}
export function Routes({person:p,compact=false}:{person:View<'identities'>,compact?:boolean}){
  const {model,open}=useApp()
  const links=model.all('connections').filter(c=>c.data.enabled&&c.data.verified)
  const name=(id:string|null)=>id?links.find(c=>c.id===id)?.data.alias??'已不可用 · '+short(id):'未指定'
  return <>
    <div className="split">{!compact&&<h3>对话连接</h3>}
      <Button disabled={!links.length&&!p.data.primary_id} onClick={()=>open('主备模型',<ActionForm submit="保存路由" build={form=>{
        const primary=str(form,'primary')||null,backup=str(form,'backup')||null
        if(backup&&(!primary||backup===primary))throw Error('请选用两个不同的连接，或清空备用连接。')
        return {type:'identity.route',expected_version:p.version,payload:{identity_id:p.id,primary_id:primary,backup_id:backup}}
      }}>
        <Field name="主连接"><select name="primary" defaultValue={p.data.primary_id??''}><Options items={links} placeholder="未指定"/></select></Field>
        <Field name="备用连接" hint="每轮可手动选择。失败后不会自动重试或切换。">
          <select name="backup" defaultValue={p.data.backup_id??''}><Options items={links} placeholder="未指定"/></select>
        </Field>
      </ActionForm>)}>{compact?'配置'+p.data.name+'的模型':'配置主备模型'}</Button>
    </div>
    <Info rows={[[ '主连接', name(p.data.primary_id)],['备用连接',name(p.data.backup_id)]]}/>
    {!links.length&&<small>请先前往「设置 → 模型连接」登记并探测连接。</small>}
  </>
}
