import {test,expect} from '@playwright/test'
import {writeFileSync} from 'node:fs'
import {join} from 'node:path'
import {prepare,addLink,verifyLink,routePerson,threeTurns} from '../tests/chat-flow'
import {read} from '../tests/desk'

test('T26 + T27 • explicit public DeepSeek acceptance, no automatic retries',async({page,baseURL})=>{
  const root=process.env.CLOSURE_EVIDENCE!
  expect(process.env.CLOSURE_PUBLIC_RUN).toBe('deepseek-5')
  expect(process.env.CLOSURE_M4_DEEPSEEK_FILE).toBeUndefined()
  expect(process.env.DEEPSEEK_API_KEY).toBeUndefined()
  expect(process.env.CLOSURE_M4_POLICY).toBeUndefined()
  const errors=await prepare(page,baseURL)
  await expect(page.locator('.account-overview')).toContainText('仅限公开验收样例')
  expect(read('turns')).toHaveLength(0)
  for(const [alias,limit] of [['主通道',6],['备用',3]] as const){
    await addLink(page,alias,limit)
    await verifyLink(page,alias)
  }
  await page.screenshot({path:join(root,'m4-live-connections.png'),animations:'disabled'})
  await routePerson(page,'青桐','主通道','备用')
  await routePerson(page,'观澜','备用')
  const proof=await threeTurns(page,root)
  expect(errors).toEqual([])
  expect(page.video()).not.toBeNull()
  writeFileSync(join(root,'browser.json'),JSON.stringify({status:'passed',...proof},null,2)+'\n',{mode:0o600})
})
