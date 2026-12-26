import { mkdirSync, writeFileSync } from 'node:fs'
import { isAbsolute, join } from 'node:path'
import { expect, test } from '@playwright/test'
import { basePath, contractVersion, operations, type SnapshotView } from '../src/contract.generated'
import { button, fresh, nav, pair } from './desk'

const labels = {
  openai:'OpenAI',deepseek:'DeepSeek',codex:'Codex CLI',claude:'Claude Code CLI',
  mcp:'MCP',research:'科研复现',engineering:'隔离工程变更',
}
const snapshotPath=basePath+operations.getSnapshot.path

test('T16 F09 · distinguish controller status, missing probes and read-only M2 evidence',async({page,baseURL})=>{
  test.skip(!fresh,'Requires a disposable controller and an isolated PostgreSQL database.')
  const errors:string[]=[]
  const external:string[]=[]
  const writes:string[]=[]
  let snapshots=0
  await page.clock.install()
  page.on('pageerror',err=>errors.push(err.message))
  await page.route('**/*',route=>{
    const req=route.request()
    const url=new URL(req.url())
    if(url.pathname===snapshotPath)snapshots++
    if(url.origin!==baseURL){
      external.push(url.protocol)
      return route.abort()
    }
    if(req.method()!=='GET'&&url.pathname!==basePath+operations.pairOwner.path)writes.push(url.pathname)
    return route.continue()
  })

  const initial=page.waitForResponse(r=>new URL(r.url()).pathname===snapshotPath)
  await pair(page)
  const snapshot:SnapshotView=await (await initial).json()
  expect(snapshot.coverage).toBe('complete')
  const control=snapshot.resources.find(r=>r.kind==='system')
  const health=snapshot.resources.find(r=>r.kind==='health')
  if(!health||!control)throw Error('Missing controller readings')
  expect(control.data.phase).toBe('M2')
  expect(control.data.live_effects).toBe(false)
  await expect(page.locator('.bar .env')).toHaveText('M2 · 受控接入')
  await expect(page.locator('.workspace')).not.toContainText('M2|')
  await nav(page,'设置').press('Enter')
  await expect(button(page,'接入与试点')).toHaveAttribute('aria-pressed','true')
  const panel=page.getByRole('region',{name:'接入与试点'})
  const row=(key:string)=>panel.locator('[data-source="'+key+'"]')
  const results:Record<string,string>={}
  for(const [key,label] of Object.entries(labels)){
    const records=health.data.alerts.filter(alert=>alert.startsWith('M2|'+key+'|'))
    expect(records).toHaveLength(1)
    const state=records[0].split('|')[2]
    expect(['available','unavailable','passed','blocked']).toContain(state)
    await expect(row(key)).toContainText(label)
    await expect(row(key).locator('code')).toHaveText(state)
    results[key]=state
  }
  expect(results.openai).toBe('unavailable')
  expect(results.deepseek).toBe('unavailable')
  await expect(panel.getByRole('button')).toHaveCount(0)
  await expect(panel).toContainText('外部写入已关闭')
  const root=process.env.CLOSURE_EVIDENCE
  if(root){
    if(!isAbsolute(root))throw Error('Evidence path must be absolute')
    mkdirSync(root,{recursive:true})
    await expect(page.locator('input[type=password],input[name=token]')).toHaveCount(0)
    await page.screenshot({path:join(root,'t16-f09.png'),animations:'disabled'})
  }

  await test.step('Display-only synthetic negative controls, separate from the actual controller results',async()=>{
    await page.route('**'+snapshotPath+'?*',async route=>{
      const response=await route.fetch()
      const copy:SnapshotView=await response.json()
      const reading=copy.resources.find(r=>r.kind==='health')
      if(!reading)throw Error('Missing health projection')
      reading.data.alerts=['M2|openai|available','M2|codex|unknown','M2|mcp|available','M2|mcp|unavailable',
        'M2|research|passed','M2|engineering|blocked']
      await route.fulfill({response,json:copy})
    })
    await button(page,'刷新视图').click()
    await expect(row('openai').locator('code')).toHaveText('available')
    await expect(row('research').locator('code')).toHaveText('passed')
    await expect(row('engineering').locator('code')).toHaveText('blocked')
    for(const key of ['deepseek','claude','codex','mcp']){
      await expect(row(key).locator('code')).toHaveText('unavailable')
      await expect(row(key)).toContainText('未知')
    }
    await page.unroute('**'+snapshotPath+'?*')
    await button(page,'全局暂停').click()
    const draft=page.getByRole('dialog').locator('[name=reason]')
    await draft.fill('保留编辑中的文本')
    const before=snapshots
    await page.clock.fastForward(30100)
    await expect(draft).toHaveValue('保留编辑中的文本')
    expect(snapshots).toBe(before)
    await button(page,'关闭窗口').click()
    const refreshed=page.waitForResponse(r=>new URL(r.url()).pathname===snapshotPath)
    await page.clock.fastForward(30100)
    expect((await refreshed).status()).toBe(200)
    await expect(row('openai').locator('code')).toHaveText('unavailable')
  })
  await button(page,'模拟能力').click()
  await expect(button(page,'登记模拟能力')).toBeVisible()
  await button(page,'登记模拟能力').click()
  const dialog=page.getByRole('dialog')
  await dialog.getByLabel('能力类别').selectOption('model')
  await expect(dialog.locator('select[name=config] option')).toHaveText(['请选择','fake.model','fake.fallback'])
  await button(page,'关闭窗口').click()
  await button(page,'接入与试点').click()
  await expect(row('openai').locator('code')).toHaveText('unavailable')
  expect(errors).toEqual([])
  expect(external).toEqual([])
  expect(writes).toEqual([])
  const report={
    suite:'F09 display only',status:'passed',contract:contractVersion,phase:control.data.phase,
    live_effects:control.data.live_effects,cursor:snapshot.as_of_cursor,controller:results,
    external_requests:external.length,commands:writes.length,
    synthetic_display_checks:['missing','invalid','conflicting','available','passed','blocked'],
    actual_provider_probes:0,screen:'t16-f09.png',draft_preserved:true,refresh_seconds:30,
  }
  if(root)writeFileSync(join(root,'t16-f09.json'),JSON.stringify(report,null,2)+'\n')
  console.log('T16 F09 '+JSON.stringify(report))
})
