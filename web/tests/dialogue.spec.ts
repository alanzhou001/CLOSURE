import {writeFileSync} from 'node:fs'
import {join} from 'node:path'
import {test,expect} from '@playwright/test'
import {button,nav,fresh,read} from './desk'
import {prepare,addLink,verifyLink,routePerson,threeTurns,composer} from './chat-flow'

test('T27 • isolated private conversation, refresh, disconnect, handoff and stop (offline transport)',async({page,baseURL})=>{
  test.skip(!fresh,'Requires isolated controller')
  const root=process.env.CLOSURE_EVIDENCE
  const errors=await prepare(page,baseURL)
  for(const [alias,limit] of [['主通道',6],['备用',3]] as const){
    await addLink(page,alias,limit)
    await verifyLink(page,alias)
  }
  await routePerson(page,'青桐','主通道','备用')
  await routePerson(page,'观澜','备用')
  const proof=await threeTurns(page,root)
  await nav(page,'首页').click()
  await button(page,'与总协调者对话').click()
  await page.getByRole('dialog').getByRole('button',{name:/3 轮/}).click()
  await expect(page.getByRole('log')).toContainText('MAPLE')
  const uploader=page.locator('input[type=file][aria-label="本地文本文件"]')
  await uploader.setInputFiles({name:'blank.txt',mimeType:'text/plain',buffer:Buffer.from('   ')})
  await expect(page.getByRole('dialog').getByRole('alert')).toContainText('有效的 UTF-8')
  await composer(page).fill('Stream this slowly')
  await button(page,'请求回复').click()
  await expect(page.locator('[data-answer=running]')).toHaveText('P')
  await button(page,'中止回复').click()
  await expect(page.locator('[data-answer=cancelled]')).toContainText('已中止')
  await page.reload()
  await expect(page.locator('[data-answer=cancelled]')).toContainText('已中止')
  expect(read('turns')).toHaveLength(6)
  await page.getByText('委托草稿 · 仅本地',{exact:true}).click()
  await button(page,'继续编排委托').click()
  const form=page.locator('.chat-plan')
  await expect(form.getByLabel('委托目标')).toHaveValue('Compare the two synthetic numbers.')
  await expect(form).not.toContainText('MAPLE')
  await expect(page.getByRole('log')).toContainText('MAPLE')
  expect(new URL(page.url()).hash).toMatch(/^#chat\//)
  await form.getByLabel('委托目标').fill('Refine locally before sending.')
  await button(page,'保存草稿').click()
  await expect(form).toContainText('草稿已保存在本机')
  await form.getByText(/^原始委托与修订记录/).click()
  await expect(form).toContainText('Compare the two synthetic numbers.')
  expect(read('intakes')).toHaveLength(1)
  expect(read('intakes')[0].data.source?.source_turn_id).toBeTruthy()
  expect(read('projects')).toHaveLength(0)
  expect(read('turns')).toHaveLength(6)
  if(root)await page.screenshot({path:join(root,'m4-handoff.png'),animations:'disabled'})
  expect(errors).toEqual([])
  if(root)writeFileSync(join(root,'t27-ui.json'),JSON.stringify({status:'passed',transport:'mock',...proof,stop:'cancelled',partial:true},null,2))
})
