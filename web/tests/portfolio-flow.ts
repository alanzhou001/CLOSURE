import {expect,type Page} from '@playwright/test'
import {execFileSync} from 'node:child_process'
import {button,read} from './desk'
import {capture,record} from './plan-flow'
import type {Portfolio,SnapshotView} from '../src/contract.generated'

const titles=['科研复现','工程修复']
export async function portfolioFlow(p:Page,live=false,controlledReview=false){
  const errors:string[]=[]
  const started=Date.now()
  const stamps:Record<string,number>={}
  p.on('pageerror',err=>errors.push(err.message))
  const observations=new Map<number,Portfolio>()
  p.on('response',async r=>{
    if(r.status()===200&&new URL(r.url()).pathname.endsWith('/snapshot')){
      try{
        const page:SnapshotView=await r.json()
        if(page.portfolio)observations.set(page.as_of_cursor,page.portfolio)
      }catch{/* cancelled page reads are not evidence */}
    }
  })
  const mark=async (s:string)=>{
    stamps[s]=Date.now()-started
    await capture(p,'portfolio-'+s)
  }
  await p.goto('/',{waitUntil:'domcontentloaded'})
  await expect(p.locator('.bar .status')).toHaveText('已同步')
  const work=p.getByRole('region',{name:'团队交付'})
  const f=p.getByRole('dialog')
  const stage=(i:number)=>{
    const key=execFileSync(process.env.CLOSURE_PYTHON!,['-m','scripts.m6_cases',String(i)],{timeout:150000,encoding:'utf-8'}).trim()
    expect(key).toMatch(/^[0-9a-f-]{36}$/)
    return key
  }
  const keys:string[]=[]
  const row=(name:string)=>p.locator('.intake-board .intake-row').filter({hasText:name})
  for(const [idx,title] of titles.entries()){
    keys.push(stage(idx))
    await expect(row(title)).toHaveCount(1)
    await row(title).click()
    await expect(f).toContainText('放行')
    await button(p,'核对建项范围').click()
    const local=f.getByRole('checkbox',{name:/同意按上表/})
    if(idx)await local.check()
    else await expect(local).toHaveCount(0)
    await f.getByRole('checkbox',{name:/我已核对本版/}).check()
    const apply=button(p,'批准并建项')
    await expect(apply).toBeDisabled()
    await f.getByRole('checkbox',{name:/我授权本版团队/}).check()
    await mark('authorize-'+idx)
    await apply.click()
    await expect(work).toHaveAttribute('data-state','executing')
    await button(p,'关闭窗口').click()
    await expect(f).toHaveCount(0)
    expect(read('runs')).toHaveLength(0)
  }
  const open=p.locator('.pf-highlight')
  await expect(open).toContainText('共享资源冲突')
  await expect(open).toContainText('观澜')
  const apps=read('applications')
  const engineering=apps.find(r=>r.data.intake_id===keys[1])!.data.project_id
  const stable=()=>JSON.stringify([read('projects'),read('graphs'),read('tasks'),read('mandates'),read('grants'),read('budgets')])
  const before=stable()
  await mark('conflict')
  await expect(p.locator('.pf-graph .net-node.identities').filter({hasText:'观澜'})).toHaveCount(1)
  await p.locator('.pf-graph .projects').filter({hasText:titles[0]}).click()
  await expect(p.locator('.inspector')).toContainText('项目责任与用量')
  await mark('responsibility')
  await button(p,'关闭详情').click()
  await open.click()
  const conflict=p.locator('.inspector')
  await expect(conflict.locator('.pf-option')).toHaveCount(2)
  await p.getByRole('button',{name:/请 CEO 建议/}).click()
  await expect(conflict).toContainText('CEO 建议优先处理',{timeout:60000})
  await mark('advice')
  await button(p,'拒绝改派，维持现状').click()
  await expect(conflict).toContainText('已维持现状')
  expect(before).toEqual(stable())
  expect(read('runs')).toHaveLength(0)
  await mark('kept')
  await p.getByLabel('优先项目').selectOption(engineering)
  await button(p,'批准新时序').dblclick()
  await expect(conflict).toContainText('时序已生效')
  await mark('ordered')
  await button(p,'关闭详情').click()
  await expect.poll(()=>read('runs').length,{timeout:20000}).toBeGreaterThan(0)
  expect(apps.find(a=>a.data.project_id===engineering)!.data.task_ids).toContain(read('runs')[0].data.task_id)
  await mark('running')
  if(controlledReview){
    const waitForQueue=async()=>{
      const newest=[...observations.values()].sort((a,b)=>b.watermark-a.watermark)[0]
      if(newest?.queue.some(q=>['failed','cancelled','stale'].includes(q.state))){
        throw new Error('Work ended before the two candidates reached review')
      }
      return p.locator('.pf-highlight').filter({hasText:'核验席位冲突'}).isVisible()
    }
    await expect.poll(waitForQueue,{timeout:200000,intervals:[150,250,500]}).toBe(true)
    await expect(p.locator('.pf-job[data-state=verifying]:visible')).toHaveCount(2)
    await mark('review')
  }
  await expect(p.locator('.intake-board')).toContainText('2 份待验收',{timeout:200000})
  expect(read('applications').map(a=>a.data.delivery_state)).toEqual(['submitted','submitted'])
  await mark('delivered')
  const events=[...observations].sort(([a],[b])=>a-b).map(([,q])=>q)
  const delivered=events.at(-1)!
  expect(delivered.queue).toHaveLength(4)
  expect(delivered.todos.filter(t=>t.kind==='applications')).toHaveLength(2)
  expect(delivered.capacity.find(c=>c.key==='review')?.limit).toEqual(1)
  expect(delivered.queue.some(q=>q.message_ids.length)).toBe(true)
  expect(delivered.queue.some(q=>q.delegation_ids.length)).toBe(true)
  expect(delivered.queue.filter(q=>q.depends_on.length)).toHaveLength(2)
  for(const [i,name] of titles.entries()){
    await row(name).click()
    await expect(work).toHaveAttribute('data-state','submitted')
    await button(p,'验收成果').click()
    await expect(button(p,'确认验收成果')).toBeDisabled()
    await f.getByRole('checkbox',{name:i?/我已核对各项成果/:/已核对引用、数据字典/}).check()
    await button(p,'确认验收成果').click()
    await expect(work).toHaveAttribute('data-state','accepted')
    await mark('signed-'+i)
    await button(p,'关闭窗口').click()
  }
  const turns=read('turns')
  const result=read('applications')
  expect(turns).toHaveLength(10)
  expect(turns.filter(t=>t.data.purpose==='coordination')).toHaveLength(1)
  expect(turns.every(t=>t.data.state==='completed')).toBe(true)
  expect(result.every(r=>r.data.delivery_state==='accepted')).toBe(true)
  expect(read('signals').filter(r=>r.data.state==='applied')).toHaveLength(1)
  expect(errors).toEqual([])
  await mark('final')
  const queue=events.map(e=>({watermark:e.watermark,queue:e.queue.map(q=>({id:q.task_id,state:q.state,blocking:q.blocked_by})),todos:e.todos.length}))
  record('t48',{live,stamps,queue,ids:keys,applications:result.map(a=>a.id),turns:turns.length,
    order:engineering,delegation:read('delegations')[0].data.choice,unchangedAfterRejection:true,
    owner:{teamApprovals:2,consult:1,keep:1,order:1,accept:2},delivered})
}
