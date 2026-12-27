import {writeFileSync} from 'node:fs'
import {join} from 'node:path'
import {test,expect} from '@playwright/test'
import {button,nav,fresh,read} from './desk'
import {prepare,card,addLink,verifyLink,routePerson} from './chat-flow'

test('T26 • two connection caps, manual routes and revocation (offline transport)',async({page,baseURL})=>{
  test.skip(!fresh,'Requires isolated controller')
  const root=process.env.CLOSURE_EVIDENCE
  const errors=await prepare(page,baseURL)
  await addLink(page,'主通道',4)
  await addLink(page,'备用',1)
  await card(page,'主通道').getByRole('button',{name:'探测'}).click()
  await page.keyboard.press('Escape')
  expect(read('turns')).toEqual([])
  await verifyLink(page,'主通道')
  await verifyLink(page,'备用')
  const calls=read('turns')
  expect(calls).toHaveLength(2)
  expect(new Set(calls.map(t=>t.data.connection_id)).size).toBe(2)
  expect(calls.every(t=>t.data.receipt&&t.data.state==='completed'&&t.data.actual_micro_usd===null)).toBeTruthy()
  await expect(card(page,'备用').getByRole('button',{name:'探测'})).toBeDisabled()
  await expect(page.getByText('已占用 2 / 12 次')).toBeVisible()
  await expect(page.locator('body')).not.toContainText('private-fixture-')
  if(await button(page,'关闭提示').isVisible())await button(page,'关闭提示').click()
  for(const width of [1440,1280,820,720,390]){
    await page.setViewportSize({width,height:900})
    await expect(button(page,'新建连接')).toBeVisible()
    expect(await page.evaluate(()=>document.body.scrollWidth<=innerWidth)).toBeTruthy()
    await expect(page.getByRole('navigation')).toHaveCount(1)
    await card(page,'备用').evaluate(e=>e.scrollIntoView({block:'center'}))
    await expect(card(page,'备用').getByRole('button',{name:'撤销'})).toBeInViewport()
    if(root)await page.screenshot({path:join(root,'m4-models-'+width+'.png'),animations:'disabled'})
  }
  await page.setViewportSize({width:1280,height:900})
  await routePerson(page,'青桐','主通道','备用')
  await routePerson(page,'观澜','备用')
  await nav(page,'设置').click()
  await card(page,'主通道').getByRole('button',{name:'撤销'}).click()
  await button(page,'确认撤销连接').click()
  await expect(card(page,'主通道')).toContainText('已撤销')
  await expect(card(page,'主通道').getByRole('button',{name:'探测'})).toHaveCount(0)
  await page.reload()
  await nav(page,'设置').click()
  await expect(card(page,'主通道')).toContainText('已撤销')
  await page.locator('.entry').filter({hasText:'连接探测'}).first().click()
  await expect(page.getByRole('complementary')).toContainText('以提供商账单为准')
  expect(read('turns')).toHaveLength(2)
  expect(errors).toEqual([])
  if(root)writeFileSync(join(root,'t26-ui.json'),JSON.stringify({status:'passed',transport:'mock',caps:[4,1],probes:2,revoked:1,auto_calls:0}))
})
