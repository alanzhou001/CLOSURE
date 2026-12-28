import { createContext, useContext, useLayoutEffect, useRef, useState } from 'react'
import type { FormEvent, ReactNode, ButtonHTMLAttributes } from 'react'
import { AlertCircle, ArrowRight, Check, ChevronRight, FileCheck2, Inbox, Loader, X } from 'lucide-react'
import type { Command, CommandResult, Preview, Resource, View } from './contract.generated'
import { Model, label, names, resourceState, short, title } from './model'
import type { Page } from './model'
import { explain, RequestError } from './api'
import type { Workspace, SessionState } from './store'

export type AppContext = {
  workspace: Workspace
  session: SessionState
  model: Model
  page: Page
  project?: View<'projects'>
  mission?: View<'missions'>
  go: (page: Page) => void
  focus: (projectId: string) => void
  inspect: (resource?: Resource) => void
  open: (title: string, content: ReactNode, wide?: boolean) => void
  close: () => void
  notify: (text: string, warning?: boolean) => void
}

export const Context = createContext<AppContext | null>(null)
export function useApp() {
  const app = useContext(Context)
  if (!app) throw new Error('Missing workspace')
  return app
}
export function Button({ tone='', className='', type='button', ...props }: ButtonHTMLAttributes<HTMLButtonElement> & {
  tone?: '' | 'primary' | 'danger' | 'quiet' | 'icon' | 'soft'
}) {
  return <button type={type} className={`btn ${tone} ${className}`} {...props} />
}
export function Section({ title, action, children, compact=false, className='' }: {
  title: ReactNode, action?: ReactNode, children: ReactNode, compact?: boolean, className?: string
}) {
  return <section className={`panel ${className}`}>
    <header className="section-head"><h2>{title}</h2><div className="actions">{action}</div></header>
    <div className={compact ? 'flush' : 'panel-body'}>{children}</div>
  </section>
}
export function Empty({ children, action }: { children: ReactNode, action?: ReactNode }) {
  return <div className="empty"><Inbox size={23} strokeWidth={1.4}/><span>{children}</span>{action}</div>
}
export function Pill({ state, children }: { state?: string, children?: ReactNode }) {
  if (!state && !children) return null
  return <span className={`pill ${state ?? ''}`}>{children ?? label(state!)}</span>
}
export function Stack({ children }: {children: ReactNode}) {
  return <div className="stack">{children}</div>
}
export function Entry({ item, heading, note, extra, onClick }: {
  item: Resource, heading?: ReactNode, note?: ReactNode, extra?: ReactNode, onClick?: () => void
}) {
  const {inspect} = useApp()
  return <button className="entry" type="button" onClick={onClick ?? (() => inspect(item))}>
    <span className="entry-body">
      <strong>{heading ?? title(item)}</strong>
      <small>{note ?? `${names[item.kind]} · v${item.version} · ${short(item.id)}`}</small>
    </span>
    {extra ?? <Pill state={resourceState(item)} />}
    <ChevronRight className="trail" size={15}/>
  </button>
}
export function Entries({ items, empty='暂无记录', render }: {
  items: Resource[], empty?: string, render?: (row: Resource) => ReactNode
}) {
  if (!items.length) return <Empty>{empty}</Empty>
  return <div className="entries">{items.map(row => render ? render(row) :
    <Entry key={row.kind+row.id} item={row}/>)}</div>
}

export function Fields({ children }: { children: ReactNode }) {
  return <div className="fields">{children}</div>
}
export function Field({ name, children, hint, wide=false }: {name: string, children: ReactNode, hint?: string, wide?: boolean}) {
  return <label className={wide ? 'field wide' : 'field'}><span>{name}</span>{children}{hint && <small>{hint}</small>}</label>
}
export function Options({items, placeholder, display}: {
  items: Resource[], placeholder?: string, display?: (r: Resource) => string
}) {
  return <>
    {placeholder !== undefined && <option value="">{placeholder}</option>}
    {items.map(i => <option key={i.kind+i.id} value={i.id}>{display?.(i) ?? title(i)}</option>)}
  </>
}
export function Info({ rows }: {rows: Array<[string, ReactNode]>}) {
  return <dl className="info">{rows.map(([key,value]) => <div key={key}><dt>{key}</dt><dd>{value ?? '—'}</dd></div>)}</dl>
}

export function Modal({ title, children, wide }: {title: string, children: ReactNode, wide?: boolean}) {
  const ref = useRef<HTMLDialogElement>(null)
  const {close} = useApp()
  const [leaving,setLeaving]=useState<''|'dirty'|'uncertain'>('')
  useLayoutEffect(() => {
    const element = ref.current!
    const source = document.activeElement
    element.showModal()
    return () => {
      element.close()
      if(source instanceof HTMLElement&&source.isConnected)source.focus({preventScroll:true})
    }
  }, [])
  const dismiss=()=>{
    if(ref.current?.querySelector('form[aria-busy=true]'))return
    const form=ref.current?.querySelector<HTMLFormElement>('form[data-guard-close=true]')
    if(form)setLeaving(form.dataset.uncertain==='true'?'uncertain':'dirty')
    else close()
  }
  return <dialog ref={ref} aria-label={title} className={wide ? 'modal full' : 'modal'} onCancel={e=>{
    e.preventDefault()
    if(leaving){setLeaving('');return}
    const back=ref.current?.querySelector<HTMLButtonElement>('[data-modal-back]')
    if(back?.getClientRects().length)back.click()
    else dismiss()
  }}>
    {leaving?<div className="modal-head guard-close" role="alert">
      <b>{leaving==='uncertain'?
        '提交结果待核对。关闭后请从委托记录核实，避免重复提交。':'关闭会丢失未保存的方案修改。'}</b>
      <div className="actions"><Button autoFocus tone="soft" onClick={()=>setLeaving('')}>继续编辑</Button>
        <Button tone="danger" onClick={close}>仍然关闭</Button></div>
    </div>:<div className="modal-head"><h2>{title}</h2><Button tone="icon" aria-label="关闭窗口" onClick={dismiss}><X/></Button></div>}
    <div className="modal-body" inert={!!leaving}>{children}</div>
  </dialog>
}

export const str = (fields: FormData, key: string) => String(fields.get(key) ?? '').trim()
export const many = (fields: FormData, key: string) => fields.getAll(key).map(String).filter(Boolean)
export const number = (fields: FormData, key: string) => Number(str(fields, key))
export const lines = (fields: FormData, key: string) => str(fields,key).split(/\r?\n/).map(s => s.trim()).filter(Boolean)

export function ErrorNotice({ error }: {error: string}) {
  return error ? <div role="alert" className="notice error"><AlertCircle/><span>{error}</span></div> : null
}

export function ActionForm({ build, children, submit='确认提交', preview=false, danger, onDone, compact=false }: {
  build: (fields: FormData) => Command
  children: ReactNode
  submit?: string
  preview?: boolean
  danger?: boolean
  onDone?: (result: CommandResult, command: Command) => void
  compact?: boolean
}) {
  const app = useApp()
  const [error,setError] = useState('')
  const [busy,setBusy] = useState(false)
  const [check,setCheck] = useState<{command:string, response:Preview}>()
  const [conflict,setConflict] = useState(false)
  const active = useRef(false)
  const request = useRef<{body:string, key: ReturnType<typeof crypto.randomUUID>} | undefined>(undefined)
  const handle = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    if (active.current) return
    active.current = true
    const form = event.currentTarget
    setBusy(true)
    setError('')
    try {
      const command = build(new FormData(form))
      const body = JSON.stringify(command)
      if (preview && check?.command !== body) {
        const response = await app.workspace.api.preview(command)
        setCheck({command:body,response})
        return
      }
      if (request.current?.body !== body) request.current = {body,key:crypto.randomUUID()}
      const receipt = await app.workspace.commit(command,request.current.key)
      request.current = undefined
      if (onDone) onDone(receipt,command)
      else app.close()
      app.notify(`已提交 · v${receipt.version} · 游标 ${receipt.cursor}`)
    } catch (e) {
      setCheck(undefined)
      if (e instanceof RequestError && e.status === 409) {
        await app.workspace.refresh()
        setConflict(true)
      }
      setError(explain(e))
    } finally {
      active.current = false
      setBusy(false)
    }
  }
  return <form className="stack" aria-busy={busy} onSubmit={handle} onChange={() => setCheck(undefined)}>
    <fieldset className="bare stack" disabled={busy}>{children}</fieldset>
    {app.session.state==='offline'&&<ErrorNotice error="连接中断。同步后再核对内容，提交结果以服务端回执为准。"/>}
    {check && <div className="preview"  role="status">
      <strong><FileCheck2/> 预览通过 · 尚未提交</strong>
      <p>{check.response.affected.length ? '受影响资源' : '无其他受影响资源'}
        {check.response.requires_approval && ' · 仍需独立批准'}</p>
      {check.response.affected.slice(0,15).map(r =>
        <div key={r.kind+r.id}>{app.model.resolve(r) ? title(app.model.resolve(r)!) : short(r.id)} · v{r.version}</div>)}
      {check.response.affected.length>15 && <small>共 {check.response.affected.length} 项</small>}
      <details><summary>核对完整预览</summary><pre>{JSON.stringify({command:JSON.parse(check.command),...check.response},null,2)}</pre></details>
    </div>}
    <ErrorNotice error={error}/>
    {conflict && <p className="muted">已重新读取视图。保留了你的输入，请核对当前版本并重新打开编辑器。</p>}
    <footer className={compact ? 'actions' : 'modal-actions'}>
      {!compact && <Button onClick={app.close}>取消</Button>}
      <Button type="submit" tone={danger ? 'danger':'primary'} disabled={busy || conflict}>
        {busy ? <Loader className="spin"/> : check ? <Check/> : <ArrowRight/>}
        {busy ? '处理中…' : preview && !check ? '预览变更' : submit}
      </Button>
    </footer>
  </form>
}
