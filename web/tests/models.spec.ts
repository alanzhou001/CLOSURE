
import {writeFileSync} from 'node:fs'
import {join} from 'node:path'
import {test,expect} from '@playwright/test'
import {button,nav,fresh,read} from './desk'
import {prepare,card} from './chat-flow'
import {addKey,allow,connect,assign} from './model-flow'

test('T26 • settings, hidden native credential flow, provider limits and assignment',async({page,baseURL})=>{
  test.skip(!fresh,'Requires isolated controller')
  const root=process.env.CLOSURE_EVIDENCE
  const errors=await prepare(page,baseURL,true,true)
  const dlg=page.getByRole('dialog')
  await expect(button(page,'新建连接')).toBeDisabled()
  await addKey(page)
  await addKey(page,'openai')
  await expect(button(page,'新建连接')).toBeDisabled()
  await allow(page,8,'0.1')
  expect(read('turns')).toHaveLength(0)
  await connect(page,'日常',3,'0.04')
  await connect(page,'复核',2,'0.025','gpt-4.1-mini-2025-04-14')
  await connect(page,'分析',1,'0.021','deepseek-v4-pro')
  await expect(card(page,'分析').getByRole('button',{name:'探测'})).toBeDisabled()
  await expect(page.getByText('已占用 3 / 8 次')).toBeVisible()
  await expect(page.locator('.account-overview')).toContainText('$0.033 / $0.100')
  await expect(card(page,'日常')).toContainText('所有者私聊、拟案和逐案授权的执行')
  await assign(page,'青桐','日常','分析')
  await assign(page,'观澜','复核','日常')
  await card(page,'日常').getByRole('button',{name:'编辑'}).click()
  await dlg.locator('[name=calls]').fill('1')
  await button(page,'保存连接').click()
  await expect(dlg).toHaveCount(0)
  await expect(card(page,'日常')).toContainText('1 / 1 次')
  await expect(card(page,'日常').getByRole('button',{name:'探测'})).toBeDisabled()
  await page.reload()
  await nav(page,'设置').click()
  await expect(page.locator('.identity-route').filter({hasText:'青桐'})).toContainText('分析')
  await expect(page.locator('.identity-route').filter({hasText:'观澜'})).toContainText('复核')
  for(const width of [1440,1280,820,720,390]){
    await page.setViewportSize({width,height:900})
    await expect(button(page,'配置青桐的模型')).toBeVisible()
    expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBeTruthy()
    await page.evaluate(()=>window.scrollTo(0,0))
    if(root)await page.screenshot({path:join(root,'m4-settings-'+width+'.png'),animations:'disabled'})
  }
  await button(page,'停用账户').click()
  await button(page,'停用并中止').click()
  await expect(dlg).toHaveCount(0)
  await expect(card(page,'复核').getByRole('button',{name:'探测'})).toBeDisabled()
  expect(read('turns').map(t=>t.data.ceiling_micro_usd).sort((a,b)=>a-b)).toEqual([5000,7000,21000])
  await expect(page.locator('body')).not.toContainText('private-fixture-')
  expect(errors).toEqual([])
  if(root)writeFileSync(join(root,'t26-settings-ui.json'),JSON.stringify({status:'passed',transport:'mock',models:3,probes:3,routes:2,auto_calls:0}))
})
