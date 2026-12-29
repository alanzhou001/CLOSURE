import {test,expect,type Page} from '@playwright/test'
import {execFileSync} from 'node:child_process'
import {join} from 'node:path'
import {mkdirSync} from 'node:fs'
import {button,fresh,nav,pair,read,cli} from './desk'
import {record} from './plan-flow'

const root=process.env.CLOSURE_EVIDENCE
const widths=[1440,1280,820,720,390]
async function fits(p:Page){
  expect(await p.evaluate(()=>document.documentElement.scrollWidth-document.documentElement.clientWidth)).toBeLessThanOrEqual(1)
}
test('T47 • cross-project work, responsive evidence, decisions and revocation',async({browser,page,baseURL})=>{
  test.skip(!fresh,'Requires an isolated web service')
  if(root)mkdirSync(root,{recursive:true})
  execFileSync(process.env.CLOSURE_PYTHON!,['tests/portfolio_fixture.py','seed'],{timeout:60000})
  cli(['pair'],cli(['issue'])+'\n')
  await pair(page)
  const auth=await page.context().storageState()
  const viewportEvidence=[]
  for(const width of widths){
    const viewport={width,height:width<800?844:960}
    const c=await browser.newContext({baseURL,storageState:auth,viewport,reducedMotion:'reduce',
      ...(root&&process.env.PLAYWRIGHT_BROWSERS_PATH?{recordVideo:{dir:join(root,'video-buffer'),size:viewport}}:{})})
    const p=await c.newPage()
    const faults:string[]=[]
    p.on('pageerror',e=>faults.push(e.message))
    try{
      await p.goto('/',{waitUntil:'domcontentloaded'})
      const highlight=p.locator('.pf-highlight')
      await expect(highlight).toContainText('共享资源冲突')
      for(const t of ['方舟','北区差异复算','南区差异复算'])await expect(highlight).toContainText(t)
      await expect(p.locator('.collaboration.still')).toBeVisible()
      const jobs=p.locator('.pf-job:visible')
      await expect(jobs).toHaveCount(2)
      await expect(jobs.first()).toContainText('待放行')
      const graph=await p.locator('.pf-graph').isVisible()
      if(graph)await expect(p.locator('.pf-graph .identities')).toHaveCount(1)
      else await expect(p.locator('.pf-mobile .pf-member')).toHaveCount(2)
      await fits(p)
      if(root)await p.screenshot({path:join(root,'t47-home-'+width+'.png')})
      await jobs.first().focus()
      await p.keyboard.press('Enter')
      await expect(p.locator('.inspector')).toContainText('待放行')
      await p.keyboard.press('Escape')
      await highlight.click()
      await expect(p.locator('.pf-option')).toHaveCount(2)
      await expect(button(p,'批准新时序')).toBeEnabled()
      await fits(p)
      if(root)await p.screenshot({path:join(root,'t47-detail-'+width+'.png')})
      await button(p,'关闭详情').click()
      await nav(p,'运行').click()
      await expect(p.locator('.pf-panel')).toContainText('全局待办 · 1')
      await p.getByLabel('待办类别').selectOption('协调')
      await expect(p.locator('.pf-panel .entry').filter({hasText:'共享资源冲突'})).toHaveCount(1)
      await fits(p)
      if(root)await p.screenshot({path:join(root,'t47-runs-'+width+'.png')})
      if(width===1440){
        await p.evaluate(()=>{document.documentElement.style.zoom='2'})
        await fits(p)
        await expect(p.getByLabel('待办类别')).toBeVisible()
        if(root)await p.screenshot({path:join(root,'t47-zoom.png')})
      }
      viewportEvidence.push({...viewport,graph,keyboard:true})
      expect(faults).toEqual([])
    }finally{
      const video=p.video()
      await c.close()
      if(root&&video){
        await video.saveAs(join(root,'t47-'+width+'.webm'))
        await video.delete()
      }
    }
  }
  await nav(page,'运行').click()
  const panel=page.locator('.pf-panel')
  const scope=page.getByLabel('待办项目范围')
  await scope.selectOption({label:'南区差异复算'})
  const kind=page.getByLabel('待办类别')
  await kind.selectOption('协调')
  await page.getByLabel('用量时段').selectOption('全部')
  await panel.locator('.entry').filter({hasText:'共享资源冲突'}).click()
  await page.context().setOffline(true)
  await expect(page.locator('.bar .status')).toHaveText('数据陈旧')
  await expect(page.locator('.inspector')).toContainText('快照已陈旧')
  await expect(button(page,'批准新时序')).toHaveCount(0)
  await page.context().setOffline(false)
  await expect(page.locator('.bar .status')).toHaveText('已同步')
  await expect(panel.locator('.entry').filter({hasText:'共享资源冲突'})).toHaveCount(1)
  await button(page,'拒绝改派，维持现状').click()
  await expect(page.locator('.inspector')).toContainText('已维持现状')
  await page.keyboard.press('Escape')
  await expect(kind).toHaveValue('协调')
  await expect(scope.locator('option:checked')).toHaveText('南区差异复算')
  await expect(page.getByLabel('用量时段')).toHaveValue('全部')
  await expect(panel).toContainText('当前筛选 0 项')
  await expect(panel).toContainText('全局待办 · 2')
  await kind.selectOption('')
  await expect(panel).toContainText('当前筛选 1 项')
  await scope.selectOption('')
  await expect(panel).toContainText('当前筛选 2 项')
  expect(read('runs')).toHaveLength(0)
  expect(read('signals')).toHaveLength(1)
  await expect(panel.locator('.pf-total')).toContainText('2 次调用')
  const realMeter=await panel.locator('.pf-total').innerText()
  await page.route('**/snapshot*',async route=>{
    const response=await route.fetch()
    const json=await response.json()
    if(json.portfolio)for(const row of json.portfolio.usage){
      row.input_tokens=null
      row.output_tokens=null
      row.estimated=null
    }
    await route.fulfill({response,json})
  })
  await button(page,'刷新视图').click()
  await expect(panel.locator('.pf-total')).toContainText('Token 未知')
  await expect(panel.locator('.pf-total')).toContainText('估算 未知')
  await page.unroute('**/snapshot*')
  await page.context().clearCookies()
  await button(page,'刷新视图').click()
  await expect(page.locator('input[name=token]')).toBeVisible()
  await expect(page.locator('.pf-panel,.pf-map,.inspector,.workspace')).toHaveCount(0)
  expect(await page.evaluate(()=>[sessionStorage.length,localStorage.length])).toEqual([0,0])
  record('t47',{viewportEvidence,offline:true,recovered:true,zoom:2,realMeter,missingUsageInjection:true,revocation:true,filtered:[1,0,1,2]})
})
