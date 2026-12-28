import {expect,type Page} from '@playwright/test'
import {button,nav,pair,cli} from './desk'

export async function prepare(page:Page, baseURL:string|undefined, bootstrap=true,managed=false,
  roles:readonly [string,string]=['解答问题','解答问题']){
  const errors:string[]=[]
  page.on('pageerror',err=>errors.push(err.name))
  page.on('console',msg=>{if(msg.text().includes('private-fixture-'))errors.push('credential in logs')})
  await page.route('**/*',route=>{
    const req=route.request()
    if(new URL(req.url()).origin!==baseURL||req.postData()?.includes('private-fixture-')){
      errors.push('unexpected outbound request')
      return route.abort()
    }
    return route.continue()
  })
  await page.emulateMedia({reducedMotion:'reduce'})
  if(bootstrap)cli(['pair'],cli(['issue'])+'\n')
  await pair(page)
  for(const [name,chief] of [['青桐',true],['观澜',false]] as const){
    await button(page,'新建长期身份').click()
    const dlg=page.getByRole('dialog')
    await dlg.getByLabel('显示名称').fill(name)
    await dlg.getByLabel('职责').fill(roles[chief?0:1])
    if(chief)await dlg.getByLabel('总协调者').check()
    await button(page,'保存身份').click()
    await expect(dlg).toHaveCount(0)
  }
  await nav(page,'设置').click()
  if(!managed)await expect(button(page,'新建连接')).toBeEnabled()
  return errors
}
export const card=(page:Page,alias:string)=>page.getByRole('article',{name:alias,exact:true})
export async function addLink(page:Page,alias:string,count:number){
  const dlg=page.getByRole('dialog')
  await button(page,'新建连接').click()
  await dlg.getByLabel('连接名称').fill(alias)
  await dlg.locator('[name=calls]').fill(String(count))
  await dlg.locator('[name=funds]').fill(String(5000*count))
  await button(page,'保存连接').click()
  await expect(dlg).toHaveCount(0)
  await expect(card(page,alias)).toContainText('待探测')
}
export async function verifyLink(page:Page,alias:string){
  await card(page,alias).getByRole('button',{name:'探测',exact:true}).click()
  await button(page,'确认探测').click()
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await expect(card(page,alias)).toContainText('已验证',{timeout:55_000})
}
export async function routePerson(page:Page,name:string,primary:string,backup?:string){
  await nav(page,'首页').click()
  await button(page,'查看'+name+'的身份').click()
  await button(page,'配置主备模型').click()
  const dlg=page.getByRole('dialog')
  await dlg.locator('[name=primary]').selectOption({label:primary})
  if(backup)await dlg.locator('[name=backup]').selectOption({label:backup})
  await button(page,'保存路由').click()
  await expect(dlg).toHaveCount(0)
  await expect(page.getByRole('complementary')).toContainText(primary)
  await page.keyboard.press('Escape')
}

import {randomInt,createHash} from 'node:crypto'
import {join} from 'node:path'
import {read} from './desk'
import {basePath,contractVersion} from '../src/contract.generated'

export const composer=(page:Page)=>page.getByLabel('输入对话内容')
const answer=(page:Page,number:number)=>page.getByRole('article',{name:'第 '+number+' 轮'}).locator('[data-answer]')
const digest=(text:string)=>createHash('sha256').update(text).digest('hex')

export async function enterChat(page:Page){
  await button(page,'与总协调者对话').click()
  await button(page,'新建对话').click()
  await expect(composer(page)).toBeEnabled()
}
export async function threeTurns(page:Page,root?:string){
  const [a,b,corrected]=[randomInt(10000,40000),randomInt(40000,70000),randomInt(70000,100000)]
  const msg=[
    'Turn 1. Remember A='+a+' and B='+b+' and the marker in the file. Reply with exactly OK.',
    'Turn 2. Correction: replace A with '+corrected+'. Keep B unchanged. Reply with exactly OK.',
    'Turn 3. Report the current values of A and B, the file name and marker. Cite the correction by turn number and quote the exact replacement instruction. Use the form A=number, B=number, file=filename, marker=value, source=Turn N: quote.',
  ]
  const sample={name:'marker.txt',mimeType:'text/plain',buffer:Buffer.from('CHECKPOINT=MAPLE')}
  expect(read('projects')).toEqual([])
  expect(read('turns')).toHaveLength(2)
  await enterChat(page)
  const dlg=page.getByRole('dialog')
  const input=composer(page)
  const request=button(page,'请求回复')
  const attach=page.locator('input[type=file][aria-label="本地文本文件"]')
  await attach.setInputFiles(sample)
  await expect(dlg).toContainText(sample.name)
  await input.fill(msg[0])
  await button(page,'保存未发送').click()
  await expect(dlg).toContainText('已保存未发送草稿')
  await page.reload({waitUntil:'domcontentloaded'})
  await expect(input).toHaveValue(msg[0])
  await expect(dlg).toContainText(sample.name)
  expect(read('turns')).toHaveLength(2)
  await request.click()
  await expect(answer(page,1)).toHaveAttribute('data-answer','completed',{timeout:55_000})
  await expect(answer(page,1)).toHaveText('OK')
  expect(read('turns')).toHaveLength(3)
  const routes=read('connections')
  const primary=routes.find(c=>c.data.alias==='主通道')!
  const backup=routes.find(c=>c.data.alias==='备用')!
  await page.getByLabel('本轮模型连接').selectOption(backup.id)
  await input.fill(msg[1])
  // Drop the browser acknowledgement only AFTER the command has committed.
  let dropped=''
  let submitted=0
  page.on('request',q=>{
    if(q.url().endsWith('/commands')&&q.postDataJSON()?.type==='turn.request')submitted++
  })
  await page.route('**/api/v1/commands',async route=>{
    const response=await route.fetch({maxRedirects:0,maxRetries:0})
    if(response.status()!==200)return route.fulfill({response})
    dropped=(await response.json()).resource.id
    await route.abort('connectionreset')
  },{times:1})
  await request.click()
  await expect.poll(()=>dropped).toMatch(/^[a-f0-9-]{36}$/)
  await page.context().setOffline(true)
  await page.waitForTimeout(450)
  await page.context().setOffline(false)
  await page.reload({waitUntil:'domcontentloaded'})
  await expect(answer(page,2)).toHaveAttribute('data-answer','completed',{timeout:55_000})
  await expect(answer(page,2)).toHaveText('OK')
  const afterLoss=read('turns')
  expect(afterLoss).toHaveLength(4)
  expect(afterLoss[3].id).toBe(dropped)
  expect(afterLoss[3].data.connection_id).toBe(backup.id)
  expect(submitted).toBe(1)
  await page.reload({waitUntil:'domcontentloaded'})
  await expect(answer(page,2)).toHaveText('OK')
  await expect(input).toHaveValue('')
  await expect(page.getByLabel('本轮模型连接')).toHaveValue(primary.id)
  expect(read('turns')).toHaveLength(4)
  for(const value of [a,b,corrected])expect(msg[2]).not.toContain(String(value))
  await input.fill(msg[2])
  await request.click()
  await expect(answer(page,3)).toHaveAttribute('data-answer','completed',{timeout:55_000})
  const response=(await answer(page,3).innerText()).trim()
  expect(response).toMatch(new RegExp('A\\s*=\\s*'+corrected+'\\b','i'))
  expect(response).toMatch(new RegExp('B\\s*=\\s*'+b+'\\b','i'))
  expect(response).toMatch(/marker\.txt/i)
  expect(response).toContain('MAPLE')
  expect(response).toMatch(/turn\s*2\b/i)
  expect(response).toMatch(new RegExp('replace A with '+corrected,'i'))
  expect(response).not.toContain(String(a))
  const results=read('turns')
  expect(results).toHaveLength(5)
  expect(results.map(c=>c.data.connection_id)).toEqual([primary.id,backup.id,primary.id,backup.id,primary.id])
  expect(results.every(c=>c.data.state==='completed'&&c.data.receipt&&c.data.actual_micro_usd===null)).toBe(true)
  expect(submitted).toBe(2)
  const [thread]=read('conversations')
  const users=read('identities')
  const other=users.find(p=>p.id!==thread.data.identity_id)!
  const denied=await page.evaluate(async ({url,version})=>{
    const res=await fetch(url,{headers:{'X-Closure-Contract':version}})
    return {status:res.status,body:await res.text()}
  },{url:basePath+'/identities/'+other.id+'/conversations/'+thread.id,version:contractVersion})
  expect(denied.status).toBe(404)
  expect(denied.body).not.toContain(String(corrected))
  expect(denied.body).not.toContain('MAPLE')
  await expect(dlg.getByRole('log')).toContainText(msg[1])
  expect(await page.evaluate(()=>[localStorage.length,sessionStorage.length])).toEqual([0,0])
  for(const width of [1440,1280,820,720,390]){
    await page.setViewportSize({width,height:900})
    await expect(request).toBeVisible()
    await expect(answer(page,3)).toBeInViewport()
    expect(await dlg.evaluate(e=>e.scrollWidth<=e.clientWidth+1)).toBeTruthy()
    expect(await page.evaluate(()=>document.body.scrollWidth<=innerWidth)).toBeTruthy()
    if(root)await page.screenshot({path:join(root,'m4-chat-'+width+'.png'),animations:'disabled'})
  }
  await page.setViewportSize({width:1440,height:960})
  await page.evaluate(()=>{document.documentElement.style.zoom='2'})
  await expect(request).toBeInViewport()
  expect(await dlg.evaluate(e=>e.scrollWidth<=e.clientWidth+1)).toBeTruthy()
  if(root)await page.screenshot({path:join(root,'m4-chat-zoom.png'),animations:'disabled'})
  await page.evaluate(()=>{document.documentElement.style.zoom=''})
  await button(page,'转为委托').click()
  await dlg.getByLabel('委托意图').fill('Compare the two synthetic numbers.')
  await button(page,'保存委托草稿').click()
  await expect(dlg).toContainText('尚未建项')
  await page.reload({waitUntil:'domcontentloaded'})
  await expect(dlg).toContainText('委托草稿 · 仅本地')
  await page.keyboard.press('Escape')
  await expect(dlg).toHaveCount(0)
  expect(new URL(page.url()).hash).toBe('')
  await button(page,'查看观澜的身份').click()
  await page.getByRole('complementary').getByRole('button',{name:'与观澜对话'}).click()
  await expect(dlg).not.toContainText('继续对话')
  await expect(dlg).not.toContainText('MAPLE')
  await page.keyboard.press('Escape')
  await page.keyboard.press('Escape')
  expect(read('projects')).toEqual([])
  expect(read('turns')).toHaveLength(5)
  return {a,b,corrected,dialogue:msg.map((question,i)=>({question,answer:['OK','OK',response][i]})),
    attachment:{name:sample.name,text:sample.buffer.toString(),sha256:digest(sample.buffer.toString())},
    disconnect:{accepted_work_sha256:digest(JSON.stringify(dropped)),observed_turns:afterLoss.length-2,post_attempts:1,
      receipt:afterLoss[3].data.receipt,offline_ms:450,delivery:'committed-ack-dropped'},
    wrong_identity_status:denied.status,automatic_calls:0,projects:0}
}
