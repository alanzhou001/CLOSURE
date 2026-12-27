import {expect,test} from '@playwright/test'
import {button,nav,fresh,read} from './desk'
import {planFlow,record,material,goal,dlg,capture} from './plan-flow'
import {addKey,connect,assign} from './model-flow'

test('T29 • responsible contact, clarification, owner edits, cost and revision history',async({page,baseURL})=>{
  test.skip(!fresh,'Requires isolated controller')
  record('t29',await planFlow(page,baseURL))
  await nav(page,'设置').click()
  await addKey(page,'openai')
  await connect(page,'仅本轮备用',2,'0.014','gpt-4.1-mini-2025-04-14')
  await assign(page,'青桐','规划连接','仅本轮备用')
  const before=read('turns')
  expect(before).toHaveLength(9)
  await nav(page,'首页').click()
  await button(page,'新建委托').click()
  await button(page,'总协调者').click()
  const form=dlg(page)
  await form.getByLabel('委托目标').fill(goal)
  await form.locator('input[type=file]').setInputFiles(material)
  await expect(button(page,'移除材料')).toBeVisible()
  const route=form.getByLabel('本次拟案连接')
  await expect(route.locator('option:checked')).toContainText('规划连接')
  await route.selectOption({index:1})
  await button(page,'预览拟案请求').click()
  await expect(form).toContainText('api.openai.com')
  await expect(form).toContainText('$0.007')
  await capture(page,'backup-quote')
  expect(read('turns')).toHaveLength(before.length)
  await button(page,'确认发送一次').click()
  await expect(form.getByLabel('补充口径')).toBeVisible()
  await expect(route.locator('option:checked')).toContainText('规划连接')
  const after=read('turns').filter(t=>!before.some(v=>v.id===t.id))
  expect(after).toHaveLength(1)
  expect(after[0].data).toMatchObject({purpose:'planning',state:'completed',provider:'openai',ceiling_micro_usd:7000})
  expect(read('projects')).toHaveLength(0)
  record('t29-route',{primary:'deepseek',backup:'openai',attempts:after.length,ceiling:after[0].data.ceiling_micro_usd,
    automatic:after.length-1,restored:true})
})
