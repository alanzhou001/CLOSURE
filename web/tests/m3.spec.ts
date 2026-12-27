import {execFileSync} from 'node:child_process'
import {writeFileSync} from 'node:fs'
import {join} from 'node:path'
import {test,expect} from '@playwright/test'
import {button,nav,pair,cli,read,fresh} from './desk'

test('T20 F10 · M3 schedules, shadow, replay and global navigation',async({page,baseURL})=>{
  test.skip(!fresh,'Requires private browser database')
  const root=process.env.CLOSURE_EVIDENCE
  const errors:string[]=[]
  page.on('pageerror',e=>errors.push(e.message))
  const outside:string[]=[]
  await page.route('**/*',r=>{
    if(new URL(r.request().url()).origin!==baseURL){outside.push(r.request().method());return r.abort()}
    return r.continue()
  })
  execFileSync(process.env.CLOSURE_PYTHON!,['tests/m3_fixture.py'])
  cli(['pair'],cli(['issue'])+'\n')
  await page.emulateMedia({reducedMotion:'reduce'})
  await pair(page)
  const graph=page.getByRole('region',{name:'全局协作图'})
  await expect(graph.locator('.project-node')).toHaveCount(2)
  for(const width of [1440,1280,820,390,720]){
    await page.setViewportSize({width,height:900})
    expect(await page.evaluate(()=>document.body.scrollWidth<=innerWidth)).toBeTruthy()
    if(root)await page.screenshot({path:join(root,'m3-'+width+'.png')})
  }
  await page.setViewportSize({width:1280,height:870})
  await graph.locator('.project-node').last().press('Enter')
  await expect(page.getByRole('complementary')).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(page.getByRole('complementary')).toHaveCount(0)
  for(const name of ['Space','Agents','Knowledge','设置'])await nav(page,name).click()
  await button(page,'恢复配色').click()
  await nav(page,'运行').click()
  await expect(page.getByText('发送已禁用',{exact:true})).toBeVisible()
  await button(page,'新建计划').click()
  await button(page,'登记计划').click()
  await expect(button(page,'停用计划')).toBeVisible()
  const [r]=read('schedules')
  expect(r.data.timezone).toBe('Asia/Shanghai')
  expect(r.data.next_at).toContain('T02:00:')
  await button(page,'修订计划').click()
  await page.locator('[name=mode]').selectOption('skip')
  await button(page,'确认修订').click()
  await expect(page.locator('dialog')).toHaveCount(0)
  for(const action of ['停用计划','重新启用']){
    await button(page,action).click()
    await page.locator('dialog [name=reason]').fill('验收')
    await button(page,'确认提交').click()
    await expect(page.locator('dialog')).toHaveCount(0)
    expect(read('schedules')[0].data.enabled).toBe(action==='重新启用')
  }
  expect(read('occurrences')).toHaveLength(0)
  expect(read('runs')).toHaveLength(2)
  for(const v of ['v2','v1']){
    cli(['policy',v])
    await button(page,'刷新视图').click()
    await expect(page.getByText('当前选择策略 '+v,{exact:false})).toBeVisible()
  }
  expect(errors).toEqual([])
  expect(outside).toEqual([])
  if(root){
    await page.screenshot({path:join(root,'m3-schedule.png')})
    writeFileSync(join(root,'t20-f10.json'),JSON.stringify({status:'passed',schedule:read('schedules')[0].data,external:outside,errors}))
  }
})
