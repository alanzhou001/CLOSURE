import { expect, test } from '@playwright/test'
import type { Command, CommandResult, Event, SnapshotView } from '../src/contract.generated'
import { contractVersion } from '../src/contract.generated'
import { button, cli, evidence, fresh, nav, read } from './desk'

const snapshots='**/api/v1/snapshot?*'
const events='**/api/v1/events'

test('T14 · 1001-row snapshot, concurrent changes, stream recovery, revocation and session loss',async({page,baseURL})=>{
  test.skip(!fresh,'Requires an isolated empty instance.')
  const proof=evidence(page,'transport')
  const facts:Record<string,unknown>={}
  const http=page.request
  const headers={'X-Closure-Contract':contractVersion,Origin:baseURL!}
  cli(['pair'],cli(['issue'])+'\n')
  expect(read('spaces')).toHaveLength(0)
  cli(['setup'])

  const bind=await http.post('/api/v1/session/pair',{headers,data:{pairing_token:cli(['issue'])}})
  expect(bind.status()).toBe(204)
  const token=(await (await http.get('/api/v1/session/csrf',{headers})).json()).csrf_token
  const submit=async(data:Command):Promise<CommandResult>=>{
    const r=await http.post('/api/v1/commands',{data,headers:{...headers,
      'X-CSRF-Token':token,'Idempotency-Key':crypto.randomUUID(),
    }})
    expect(r.status()).toBe(200)
    const receipt=await r.json()
    await r.dispose()
    return receipt
  }
  const addSpace=(name:string)=>submit({type:'space.create',expected_version:null,payload:{name}})
  const seed:SnapshotView=await (await http.get('/api/v1/snapshot?limit=200',{headers})).json()
  expect(seed.coverage).toBe('complete')
  const grant=read('grants')[0]
  const count=1001-seed.resources.length
  const sample=await addSpace('第一批空间')
  for(let start=1;start<count;start+=8){
    await Promise.all(Array.from({length:Math.min(count-start,8)},(_,j)=>addSpace('分页 '+(start+j))))
  }
  let writes=0
  const cursors:number[]=[]
  page.on('request',r=>{
    if(r.url().endsWith('/events'))cursors.push(Number(r.headers()['last-event-id']))
    if(r.method()==='POST')writes++
  })
  const status=page.locator('.bar .status')
  await test.step('All six pages are pinned to one view and catch up with actual SSE',async()=>{
    const pages:SnapshotView[]=[]
    let last=0
    await page.route(snapshots,async route=>{
      const response=await route.fetch()
      const snapshot:SnapshotView=await response.json()
      pages.push(snapshot)
      if(pages.length===1){
        const updates=await Promise.all([
          addSpace('并发新增'),
          submit({type:'entity.state',expected_version:sample.version,
            payload:{resource:{kind:'space',id:sample.resource.id},state:'archived'}}),
        ])
        last=Math.max(...updates.map(e=>e.cursor))
      }
      await route.fulfill({response})
    })
    await page.goto('/',{waitUntil:'domcontentloaded'})
    await expect(status).toHaveText('已同步')
    await expect(page.locator('.workspace .info')).toContainText('#'+last)
    expect(pages).toHaveLength(6)
    expect(new Set(pages.map(p=>p.view_id)).size).toEqual(1)
    expect(new Set(pages.map(p=>p.as_of_cursor)).size).toEqual(1)
    const batch=pages.flatMap(p=>p.resources)
    expect(new Set(batch.map(r=>r.kind+r.id)).size).toEqual(1001)
    expect(batch.find(r=>r.id===sample.resource.id)?.data).toMatchObject({state:'active'})
    expect(batch.some(r=>r.kind==='spaces'&&r.data.name==='并发新增')).toBe(false)
    expect(cursors[0]).toBe(pages[0].as_of_cursor)
    Object.assign(facts,{pageSize:200,pages:pages.length,resources:batch.length,initialCursor:cursors[0],updatedCursor:last})
    await nav(page,'空间').press('Enter')
    const list=page.locator('.workspace .panel').filter({has:page.getByText('空间目录',{exact:true})}).locator('.entry')
    await expect(list.filter({hasText:'第一批空间'})).toContainText('已归档')
    await expect(list.filter({hasText:'并发新增'})).toHaveCount(1)
    const expected=read('spaces').map(s=>s.data.name).sort()
    expect((await list.locator('strong').allTextContents()).sort()).toEqual(expected)
    await page.unroute(snapshots)
  })
  await test.step('An authorization change between pages invalidates the entire view with 410',async()=>{
    const statuses:number[]=[]
    const views:string[]=[]
    await page.route(snapshots,async route=>{
      const response=await route.fetch()
      statuses.push(response.status())
      if(response.ok()){
        const row:SnapshotView=await response.json()
        views.push(row.view_id)
      }
      if(statuses.length===1){
        await submit({type:'grant.configure',expected_version:grant.version,
          payload:{action:'revoke',grant_id:grant.id,reason:'中途撤权'}})
      }
      await route.fulfill({response})
    })
    await page.reload({waitUntil:'domcontentloaded'})
    await expect.poll(()=>statuses.length).toBeGreaterThanOrEqual(8)
    await expect(status).toHaveText('已同步')
    expect(statuses.slice(0,2)).toEqual([200,410])
    facts.revocationStatuses=statuses
    expect(views[0]).not.toEqual(views[1])
    expect(new Set(views.slice(1)).size).toEqual(1)
    await page.unroute(snapshots)
    await nav(page,'设置').click()
    await button(page,'授权').click()
    await expect(page.locator('.workspace .entry').filter({hasText:'已撤销'})).toHaveCount(1)
  })
  await test.step('Offline notice, replay from last applied cursor and a live authorization change',async()=>{
    const last=cursors.at(-1)
    const streams=cursors.length
    await page.context().setOffline(true)
    await expect(status).toHaveText('数据陈旧')
    await proof.capture('offline')
    cli(['pause'])
    await page.context().setOffline(false)
    await expect(status).toHaveText('已同步')
    await expect(button(page,'恢复调度')).toBeVisible()
    expect(cursors[streams]).toBe(last)
    facts.reconnectedCursor=cursors[streams]
    cli(['resume'])
    await expect(button(page,'全局暂停')).toBeVisible()
    await page.locator('.workspace .entry').filter({hasText:'已撤销'}).click()
    await expect(page.locator('.inspector')).toBeVisible()
    const second=read('grants').find(r=>!r.data.revoked_at)!
    await submit({type:'grant.configure',expected_version:second.version,
      payload:{action:'revoke',grant_id:second.id,reason:'在线撤权'}})
    await expect(page.locator('.inspector')).toHaveCount(0)
    await expect(nav(page,'首页')).toHaveAttribute('aria-current','page')
    await expect(status).toHaveText('已同步')
  })
  await test.step('Inject a filtered gap, a duplicate frame, stream termination and invalid cursor',async()=>{
    const starts:number[]=[]
    let fetches=0
    page.on('request',r=>{if(r.url().endsWith('/resources/spaces/'+sample.resource.id)) fetches++})
    await page.route(events,async route=>{
      const position=Number(route.request().headers()['last-event-id'])
      starts.push(position)
      if(starts.length===1) {
        const event:Event={event_id:crypto.randomUUID(),seq:position+3,schema_version:2,
          type:'space.changed',ts:new Date().toISOString(),actor:{kind:'owner',id:crypto.randomUUID(),version:1},
          subject:sample.resource,scope_id:null,trace_id:crypto.randomUUID(),causation_id:null,
          payload:{version:sample.version,state:'archived',reason:null,refs:[]},
        }
        const frame='id: '+event.seq+'\nevent: '+event.type+'\ndata: '+JSON.stringify(event)+'\n\n'
        await route.fulfill({contentType:'text/event-stream',body:': heartbeat\n\n'+frame+frame})
      }else{
        // The synthetic cursor is ahead of the real journal. The next
        // request must receive a real HTTP 410 and reconstruct its view.
        await route.continue()
      }
    })
    const expired=page.waitForResponse(r=>r.url().endsWith('/events')&&r.status()===410)
    await page.reload({waitUntil:'domcontentloaded'})
    await expect(status).toHaveText('数据陈旧')
    await expired
    await expect.poll(()=>starts.length).toBeGreaterThanOrEqual(3)
    await expect(status).toHaveText('已同步')
    expect(starts.slice(0,3)).toEqual([starts[0],starts[0]+3,starts[0]])
    expect(fetches).toBe(1)
    Object.assign(facts,{injectedFrames:2,resourceReads:fetches,streamCursors:starts.slice(0,3),streamExpiry:410})
    await page.unroute(events)
  })
  await test.step('Identity loss drops sensitive panels, dialogs and data without triggering work',async()=>{
    await nav(page,'智能体').click()
    await page.locator('.agent').first().click()
    await button(page,'修订规格').click()
    await expect(page.getByRole('dialog')).toBeVisible()
    await page.context().clearCookies()
    await page.keyboard.press('Escape')
    await button(page,'刷新视图').click()
    await expect(page.locator('input[name=token]')).toBeVisible()
    await expect(page.locator('.inspector,.workspace,.toast,dialog')).toHaveCount(0)
    expect(read('runs')).toHaveLength(0)
    expect(writes).toBe(0)
    proof.finish({...facts,writes,cacheCleared:true})
  })
})
