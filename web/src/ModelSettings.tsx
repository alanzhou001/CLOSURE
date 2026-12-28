import {useState} from 'react'
import {KeyRound, Plus, SlidersHorizontal, ShieldCheck} from 'lucide-react'
import {date,localDate,short} from './model'
import type {ModelDirectory,View,KeyHandle} from './contract.generated'
import {ActionForm,Button,ErrorNotice,Field,Fields,Section,number,str,useApp} from './ui'
import {explain} from './api'
import {ConnectionCard,Routes,price} from './Connections'

type Directory=Extract<ModelDirectory,{managed:true}>
type Account=View<'model_accounts'>
type Link=View<'connections'>
export const vendor=(code:string)=>code==='deepseek'?'DeepSeek':'OpenAI'
const keyName=(ref:string)=>ref.endsWith('.local')?'本机已有凭据':'本机密钥 '+short(ref.split('.')[1])
export function dollars(f:FormData,key:string){
  const text=str(f,key)
  if(!/^\d+(?:\.\d{1,6})?$/.test(text))throw Error('金额以美元填写，最多六位小数。')
  const [whole,frac='']=text.split('.')
  const amount=Number(whole)*1_000_000+Number(frac.padEnd(6,'0'))
  if(!Number.isSafeInteger(amount)||amount>10_000_000_000||amount<5000)throw Error('请输入 $0.005 至 $10,000 之间的金额。')
  return amount
}

function Limits({calls,money,ceiling=5000,cap}:{calls:number,money:number,ceiling?:number,cap?:Account}){
  return <Fields>
    <Field name="调用次数上限"><input name="calls" type="number" min={1} required defaultValue={calls} max={cap?.data.max_calls??1_000_000}/></Field>
    <Field name="费用上限（美元）"><input name="funds" type="number" inputMode="decimal" required min={ceiling/1e6}
      step="0.000001" max={(cap?.data.max_micro_usd??10_000_000_000)/1e6} defaultValue={money/1e6}/></Field>
  </Fields>
}
function AccountForm({account,directory:d}:{account?:Account,directory:Directory}){
  const expires=account?.data.expires
  const limit=d.testing?16:30
  return <ActionForm submit="确认额度并启用" build={f=>{
    const max_calls=number(f,'calls'),max_micro_usd=dollars(f,'funds')
    if(max_calls<d.calls||max_micro_usd<d.committed_micro_usd)throw Error('上限不能低于已经占用的额度。')
    return {type:'account.configure',expected_version:account?.version??null,
       payload:{enabled:true,expires:new Date(str(f,'expires')).toISOString(),max_calls,max_micro_usd}}
  }}>
    <p>所有模型、智能体、探测、对话、拟案与团队执行共用此额度。任一上限用尽即停止。</p>
    {!!d.held_calls&&<p className="notice warning">团队尚有 {d.held_calls} 次预留。改变账户授权会使未完成的执行授权失效，请先处理相关委托。</p>}
    <Limits calls={account?.data.max_calls??limit} money={account?.data.max_micro_usd??200000}/>
    <Field name="授权截止时间" hint="按本机时间。延期不会清除已用额度，旧连接到期需单独核对续期。">
      <input name="expires" type="datetime-local" required defaultValue={localDate(expires&&Date.parse(expires)>Date.now()?expires:new Date(Date.now()+(d.testing?1:24*7)*3600000).toISOString())}/>
    </Field>
    <small>已占用 {d.calls} 次 · {price(d.committed_micro_usd)}。每笔按最高费率预留，失败和中止也计入。此处是使用上限，实际扣款以供应商账单为准。</small>
    <label className="check"><input type="checkbox" required/>同意按我主动选择的接收方、材料和用途发送。保存设置不会调用模型。</label>
  </ActionForm>
}

function Native({dir,refresh}:{dir:Directory,refresh:()=>void}){
  const {workspace,close,notify}=useApp()
  const [pending,setPending]=useState(false)
  const [error,setError]=useState('')
  const [provider,setProvider]=useState<KeyHandle['provider']>('deepseek')
  return <form className="stack" aria-busy={pending} onSubmit={async e=>{
    e.preventDefault()
    if(pending)return
    setPending(true);setError('')
    try{
      await workspace.api.nativeCredential(provider)
      refresh();close();notify('密钥已保存在本机，可用它新建连接。')
    } catch(e){setError(explain(e))} finally{setPending(false)}
  }}>
    <Field name="服务商"><select disabled={pending} value={provider} onChange={e=>setProvider(e.target.value as KeyHandle['provider'])}>
      {[...new Set(dir.models.map(m=>m.provider))].map(k=><option key={k} value={k}>{vendor(k)}</option>)}
    </select></Field>
    <p>下一步会在运行 CLOSURE 的 Mac 上弹出隐藏输入框。密钥以仅本人可读的文件保存在本机，工作台只接收引用。</p>
    <ErrorNotice error={error}/>
    <Button type="submit" tone="primary" disabled={pending}><KeyRound/>{pending?'等待 Mac 输入…':'打开安全输入框'}</Button>
  </form>
}

export function Configure({directory:d,account,connection:c}:{directory:Directory,account:Account,connection?:Link}){
  const [choice,setChoice]=useState(c?.data.model??d.models[0].model)
  const spec=d.models.find(s=>s.model===choice)!
  const keys=d.keys.filter(k=>k.provider===spec.provider)
  return <ActionForm submit="保存连接" build={f=>{
    const max_micro_usd=dollars(f,'funds')
    if(!keys.some(k=>k.credential_ref===str(f,'key')))throw Error('请先在设置中添加对应提供商的 API 密钥。')
    if(max_micro_usd<spec.ceiling_micro_usd)throw Error('费用上限不足以发起一次调用。')
    return {type:'connection.configure',expected_version:c?.version??null,payload:{
      connection_id:c?.id??null,alias:str(f,'alias'),rates:d.rates,model:spec.model,credential_ref:str(f,'key'),
      max_calls:number(f,'calls'),max_micro_usd,account_version:account.version,
    }}
  }}>
    <Field name="连接名称"><input name="alias" required autoComplete="off" defaultValue={c?.data.alias} maxLength={40} placeholder="例如 日常讨论"/></Field>
    <Field name="服务商与模型"><select name="model" value={choice} onChange={e=>setChoice(e.target.value as Link['data']['model'])}>
      {d.models.map(m=><option key={m.model} value={m.model}>{vendor(m.provider)} · {m.model}</option>)}
    </select></Field>
    <Field name="API 密钥引用" hint={keys.length?'保存在本机。更换密钥或模型后需重新探测。':'请先关闭此窗口，在「API 密钥」中添加 '+vendor(spec.provider)+' 的凭据。'}>
      <select key={choice} name="key" required defaultValue={c&&c.data.model===choice?c.data.credential_ref:keys[0]?.credential_ref}>
        {!keys.length&&<option value="">尚无可用密钥</option>}
        {keys.map(k=><option key={k.credential_ref} value={k.credential_ref}>{keyName(k.credential_ref)}</option>)}
      </select>
    </Field>
    <div className="route-note"><b>{spec.declared_version}</b><small>{spec.endpoint}</small>
      <small>每百万 Token 输入 {price(spec.input_price)}，输出 {price(spec.output_price)}。单次最多占用 {price(spec.ceiling_micro_usd)}。</small></div>
    <Limits calls={c?.data.max_calls??Math.min(account.data.max_calls,10)} money={c?.data.max_micro_usd??Math.min(account.data.max_micro_usd,100000)} ceiling={spec.ceiling_micro_usd} cap={account}/>
    <small>截至 {date(account.data.expires)}。修改上限不会重置已有记录。保存后请主动探测，再为智能体选用。</small>
  </ActionForm>
}

export function ModelSettings({directory:d,refresh}:{directory:Directory,refresh:()=>void}){
  const {model,open}=useApp()
  const a=model.all('model_accounts')[0]
  const ready=!!a?.data.enabled&&Date.parse(a.data.expires)>Date.now()
  const links=model.all('connections')
  return <>
    <Section title="工作台总额度" action={<>
      {a?.data.enabled&&<Button tone="quiet" onClick={()=>open('停用模型账户',<ActionForm danger submit="停用并中止" build={()=>({type:'account.configure',expected_version:a.version,payload:{...a.data,enabled:false}})}>
        <p>中止未完成的模型请求，保留既有占用与路由。再次启用前无法发送。</p></ActionForm>)}>停用账户</Button>}
      <Button tone={ready?'':'primary'} onClick={()=>open('设置调用额度',<AccountForm account={a} directory={d}/>)}><SlidersHorizontal/>{ready?'调整总额度':'设置调用额度'}</Button>
    </>}>
      {a?<div className="account-overview"><div className="stack"><h3><ShieldCheck/>{ready?'已启用':a.data.enabled?'授权已到期':'已停用'}</h3>
        <small>授权截至 {date(a.data.expires)} · {d.testing?'仅限公开验收':'探测、对话、拟案及逐案授权的执行'}</small></div>
        <div className="stack"><strong>已占用 {d.calls} / {a.data.max_calls} 次</strong>
          <progress aria-label="工作台次数占用" value={d.calls+(d.held_calls??0)} max={a.data.max_calls}/>
          {!!d.held_calls&&<small>另有团队预留 {d.held_calls} 次 · {price(d.held_micro_usd??0)}</small>}
          <small>{price(d.committed_micro_usd)} / {price(a.data.max_micro_usd)} · 按上限预留</small></div></div>
        :<p>尚未授权模型调用。先设定次数和费用上限，再探测连接、为智能体选择模型。</p>}
    </Section>
    <Section title="API 密钥" action={d.native_input&&<Button onClick={()=>open('添加 API 密钥',<Native dir={d} refresh={refresh}/>)}><KeyRound/>添加 API 密钥</Button>}>
      {d.keys.length?<div className="credential-list">{d.keys.map(k=><span key={k.credential_ref}><KeyRound size={15}/> {vendor(k.provider)} · {keyName(k.credential_ref)}</span>)}</div>
        :<small>本机尚无可用凭据。{d.native_input?'通过上方按钮安全添加。':'请检查本机已登记的凭据引用。'}</small>}
    </Section>
    <Section title="模型连接" action={<Button disabled={!ready||!d.keys.length} tone={ready?'primary':''} onClick={()=>open('新建模型连接',<Configure account={a} directory={d}/>)}><Plus/>新建连接</Button>}>
      {!links.length&&<p className="muted">每条连接可以单独限额。支持 {d.models.map(m=>m.model).join('、')}。</p>}
      <div className="model-grid">{links.map(c=><ConnectionCard key={c.id} c={c} directory={d}/>)}</div>
    </Section>
    <Section title="智能体主备分配">
      {model.directory.map(p=><article className="identity-route" key={p.id}>
        <strong>{model.name('identities',p.id)}</strong><Routes person={p} compact/>
      </article>)}
      {!model.directory.length&&<small>请先在首页创建长期身份。</small>}
    </Section>
  </>
}
