import {readFileSync} from 'node:fs'
import {expect,type Page} from '@playwright/test'
import {read,nav,button} from './desk'
import {prepare,enterChat,composer} from './chat-flow'
import {addKey,allow,connect,assign} from './model-flow'
import {ask,capture,dlg} from './plan-flow'

type Route='coordinator'|'agent'|'space'|'manual'
export type Trial={route:Route,csv:string,reference:string[][],live?:boolean,single?:boolean,redo?:boolean,revoke?:boolean,human?:boolean,wrongRows?:boolean}
const nano='gpt-5.4-nano-2026-03-17'

async function layout(p:Page,stage:string){
  for(const [width,zoom] of [[1440,1],[1280,1],[820,1],[720,1],[390,1],[1440,2]]){
    await p.setViewportSize({width,height:width===390?844:960})
    await p.evaluate(z=>{document.body.style.zoom=String(z)},zoom)
    await expect.poll(()=>p.evaluate(()=>[...document.querySelectorAll('dialog,.chat-plan,.intake-editor,.work-config,.work-delivery,.work-role,.work-proof,.work-outcome,.work-decision,.work-stats')]
      .filter(el=>el.clientWidth&&el.scrollWidth>el.clientWidth+2).map(el=>el.className))).toEqual([])
    const region=p.getByRole('region',{name:stage==='review'?'建议分工':'团队交付'})
    await region.locator('h3').first().evaluate(el=>el.scrollIntoView({block:'center'}))
    await capture(p,'team-'+stage+'-'+width+'-'+zoom)
  }
  await p.evaluate(()=>{document.body.style.zoom='1'})
}
export async function teamFlow(p:Page,baseURL:string|undefined,trial:Trial){
  const {route,live,single,redo,reference,csv}=trial
  const proofName=trial.human?'human':trial.wrongRows?'retry':route
  if(trial.human||trial.wrongRows)expect(live).toBeFalsy()
  const columns=csv.split('\n')[0].split(',')
  const group=columns[1]
  const goal='按 '+group+' 列做分组差异表和一页说明。按编号取末次修正，缺失另计，克与千克统一为克再求新减旧之和。说明中用结构化表格列出各组样本数、缺失数和差值。正文只解释整体口径、缺失处理和修正的影响，不列数字或组名。只用分组差异逐行复算和说明与授权上游数值一致这两项标准。'
  const comment='缩短执行授权时间，保留原来两项任务和标准。说明须注明缺失配对无法计算。'
  const sample={name:'sample.csv',mimeType:'text/csv',buffer:Buffer.from(csv)}
  const click=(n:string)=>button(p,n).click()
  const start=Date.now()
  const checkpoint:Record<string,number>={}
  const mark=(key:string)=>checkpoint[key]=Date.now()-start
  const errors=await prepare(p,baseURL,true,true,['数据计算及科研复现','撰写报告与评审'])
  if(!live){await addKey(p);await addKey(p,'openai')}
  await allow(p,24,'0.12')
  await connect(p,'数据组',16,'0.08')
  await connect(p,'报告组',16,'0.08',nano)
  await assign(p,'青桐','数据组',route==='coordinator'?'报告组':undefined)
  await assign(p,'观澜','报告组')
  await nav(p,'首页').click()
  expect(read('projects')).toHaveLength(0)
  expect(read('turns')).toHaveLength(2)
  const f=dlg(p)
  mark('prepared')
  if(route==='coordinator'){
    await enterChat(p)
    for(const [i,text] of [
      '公开测试 CHAT_ALONE。暂定分组列为 sector。只回复 OK。',
      '更正，分组列改为 '+group+' 。请记住更正。只回复 OK。',
      '只回复更正后的分组列的英文名称，不要附加解释。'
    ].entries()){
      if(i===2)await p.reload()
      // This choice lasts one turn. It does not authorize an execution fallback.
      await f.getByLabel('本轮模型连接').selectOption({label:'备用 · 报告组'})
      await composer(p).fill(text)
      await click('请求回复')
      const output=f.getByRole('article',{name:'第 '+(i+1)+' 轮'}).locator('[data-answer]')
      await expect(output).toHaveAttribute('data-answer','completed',{timeout:60_000})
      if(i===2)await expect(output).toContainText(group)
    }
    await composer(p).fill(goal)
    await p.locator('input[aria-label="本地文本文件"]').setInputFiles(sample)
    await expect(p.locator('.composer')).toContainText('sample.csv')
    await click('新建项目')
  }else{
    if(route==='agent'){
      await nav(p,'Agents').click()
      await click('查看观澜的身份')
      await click('交由此人拟案')
    }else if(route==='space'){
      await nav(p,'Space').click()
      await click('新建空间')
      await f.locator('[name=name]').fill('独立核对')
      await f.locator('button[type=submit]').click()
      await expect(f).toHaveCount(0)
      await p.getByRole('button',{name:/^独立核对/}).first().click()
      await click('指定接收人')
      await f.locator('select').selectOption({value:(await f.locator('option').filter({hasText:'青桐'}).getAttribute('value'))!})
      await click('保存接收人')
      await click('在此空间拟案')
    }else{
      await click('新建委托')
      await click('手工拟案')
    }
    await f.getByLabel('委托目标').fill(goal)
    await f.locator('input[type=file]').setInputFiles(sample)
  }
  await expect(button(p,'移除材料')).toBeVisible()
  if(route!=='space')await f.getByLabel('新空间名称').fill('独立核对')
  await f.getByLabel('项目名称').fill('分组差异与解释')
  await click('AI 团队执行')
  if(single)await f.getByLabel('人员安排').selectOption('solo')
  await f.getByLabel('模型请求上限').fill('8')
  await f.getByLabel('执行费用上限 · 美元').fill('0.04')
  await expect(f.getByLabel('差异表分组')).toHaveValue(group)
  await capture(p,'team-'+proofName+'-input')
  const send=async()=>{
    if(route==='coordinator'){
      const choice=f.getByLabel('本次拟案连接')
      // The previous chat's explicit backup never follows the owner into planning.
      await expect(choice.locator('option:checked')).toContainText('主 · 数据组')
    }
    await ask(p,f)
    await expect(button(p,'核对建项范围')).toBeEnabled({timeout:60_000})
  }
  if(route==='manual'){
    await click('标准与任务')
    await click('差异表与说明')
    if(trial.human)await f.getByLabel('验收标准 C2').fill('确认说明已注明数据局限')
    await click('预览手工方案')
    await click('提交方案审核')
  }else await send()
  await expect(f).toContainText('方案 v1')
  const schedule=p.getByRole('region',{name:'建议分工'})
  await expect(schedule.locator('.work-role')).toHaveCount(2)
  await click('编辑与退回')
  await click('委托内容')
  const deadline=f.getByLabel('执行授权截止')
  const before=await deadline.inputValue()
  const dt=new Date(Date.parse(before)-10*60_000)
  const until=new Date(+dt-dt.getTimezoneOffset()*60000).toISOString().slice(0,16)
  expect(before).not.toBe(until)
  await deadline.fill(until)
  await f.getByLabel('退回意见').fill(comment)
  await click('确认退回')
  if(route==='manual'){
    await click('预览手工方案')
    await click('提交方案审核')
  }else await send()
  await expect(f).toContainText('方案 v2')
  await expect(f).toContainText(comment)
  await expect(schedule).toContainText('8 次以内')
  await expect(schedule).toContainText('分组差异')
  await expect(schedule).toContainText('依据交接写说明')
  await expect(schedule).toContainText('出域范围')
  const manualGate=schedule.getByRole('group',{name:'需要人工复核的标准'})
  if(trial.human)await expect(manualGate).toContainText('确认说明已注明数据局限')
  else await expect(manualGate).toHaveCount(0)
  if(!single){
    await expect(schedule).toContainText('青桐')
    await expect(schedule).toContainText('观澜')
    await expect(schedule).toContainText(nano)
  }
  if(!live&&route==='coordinator')await layout(p,'review')
  await schedule.locator('h3').evaluate(el=>el.scrollIntoView({block:'center'}))
  await capture(p,'team-'+proofName+'-proposal')
  const proposals=read('proposals').sort((a,b)=>a.data.number-b.data.number)
  expect(proposals.map(x=>x.data.state)).toEqual(['returned','pending'])
  for(const kind of ['projects','runs','tasks'] as const)expect(read(kind)).toHaveLength(0)
  const planned=read('turns').filter(x=>x.data.purpose==='planning').length
  expect(planned).toBe(route==='manual'?0:2)
  mark('reviewed')
  await click('核对建项范围')
  await f.getByRole('checkbox',{name:/我已核对本版/}).check()
  const approve=button(p,'批准并建项')
  await expect(approve).toBeDisabled()
  await f.getByRole('checkbox',{name:/我授权本版团队/}).check()
  await expect(approve).toBeEnabled()
  if(trial.revoke){
    const concurrent=await p.context().newPage()
    await concurrent.goto('/',{waitUntil:'domcontentloaded'})
    await nav(concurrent,'设置').click()
    await button(concurrent,'停用账户').click()
    await button(concurrent,'停用并中止').click()
    await expect(button(concurrent,'设置调用额度')).toBeVisible()
    await capture(concurrent,'account-disabled')
    mark('revoked')
    await approve.click()
    await expect(f.locator('footer [role=alert]')).toBeVisible()
    await capture(p,'team-revoked')
    for(const kind of ['projects','runs','tasks','applications','teams'] as const)expect(read(kind)).toHaveLength(0)
    expect(read('turns')).toHaveLength(2)
    expect(read('proposals').map(p=>p.data.state)).toContain('pending')
    mark('prevented')
    await allow(concurrent,24,'0.12')
    await capture(concurrent,'account-enabled')
    await concurrent.close()
    await click('核对建项范围')
    await expect(f.locator('footer [role=alert]')).toBeVisible()
    await expect(approve).toHaveCount(0)
    await click('编辑与退回')
    await f.getByLabel('退回意见').fill('账户授权已更新，按同一工作范围重新送审。')
    await click('确认退回')
    await click('预览手工方案')
    await click('提交方案审核')
    await expect(f).toContainText('方案 v3')
    await expect(schedule).toContainText('8 次以内')
    await click('核对建项范围')
    await expect(f.getByRole('checkbox',{name:/我授权本版团队/})).not.toBeChecked()
    await f.getByRole('checkbox',{name:/我已核对本版/}).check()
    await expect(approve).toBeDisabled()
    await f.getByRole('checkbox',{name:/我授权本版团队/}).check()
    await expect(approve).toBeEnabled()
    expect(read('proposals').sort((a,b)=>a.data.number-b.data.number).map(x=>x.data.state))
      .toEqual(['returned','returned','pending'])
    expect(read('turns')).toHaveLength(2)
    mark('reapproved')
  }
  await capture(p,'team-'+proofName+'-consent')
  mark('approved')
  await approve.dblclick()
  const delivery=p.getByRole('region',{name:'团队交付'})
  if(trial.human){
    await expect(delivery).toContainText('等待人工复核',{timeout:60000})
    await expect(delivery).not.toHaveAttribute('data-state','submitted')
    await expect(button(p,'验收成果')).toHaveCount(0)
    await click('查看任务 B 的人工复核项')
    await expect(delivery.locator('[id^=review-]')).toBeFocused()
    await capture(p,'team-human-required')
    await expect(button(p,'提交独立评审')).toBeDisabled()
    await delivery.getByLabel('评审理由').fill('已逐项核对授权输入、说明与缺失情况。')
    await expect(button(p,'提交独立评审')).toBeDisabled()
    const required=delivery.getByRole('checkbox',{name:/已依据以上版本核对/})
    await expect(required).toHaveCount(2)
    for(const checkbox of await required.all())await checkbox.check()
    await click('提交独立评审')
    mark('assessed')
  }
  const state=()=>delivery.getAttribute('data-state')
  const wait=async()=>{
    await expect.poll(state,{timeout:180_000,intervals:[500,1000,2000]}).toMatch(/submitted|blocked|stale|stopped/)
    await expect(delivery).toHaveAttribute('data-state','submitted')
    const table=delivery.locator('tbody')
    await expect(table).toBeVisible()
    const actual=await table.locator('tr').evaluateAll(rows=>rows.map(row=>Array.from(row.querySelectorAll('td')).map(c=>c.innerText)))
    expect(actual).toEqual(reference)
    await expect(delivery).toContainText('独立核验 2 / 2')
    await expect(delivery).toContainText('负责人汇总')
    await expect(delivery).toContainText('引用值 '+reference[0][3])
    await expect(delivery).toContainText('上游回执')
    await expect(delivery).toContainText('上升，配对完整')
    await expect(delivery).toContainText('有缺失')
  }
  await wait()
  mark('submitted')
  if(route==='coordinator'){
    await p.reload()
    await expect(delivery).toHaveAttribute('data-state','submitted',{timeout:20_000})
    await expect(dlg(p)).toHaveAccessibleName('与青桐对话')
    if(!live)await layout(p,'delivery')
  }
  const table=delivery.locator('tbody')
  await table.evaluate(el=>el.scrollIntoView({block:'center'}))
  await capture(p,'team-'+proofName+'-table')
  if(trial.wrongRows){
    await expect(delivery).toContainText('任务 B 的返工次数已用完')
    await expect(delivery).toContainText('修订依据')
    await expect(button(p,'退回返工')).toHaveCount(0)
    const failed=read('reviews').filter(x=>x.data.status==='fail')
    expect(failed).toHaveLength(1)
    const checked=read('runs')
    expect(checked).toHaveLength(3)
    const task=failed[0].data.request.task_id
    const rejected=failed[0].data.request.target_run_id
    expect(checked.filter(x=>x.data.task_id===task)).toHaveLength(2)
    expect(checked.some(x=>x.id===rejected&&x.data.task_id===task)).toBe(true)
    const notice=delivery.getByText(/的返工次数已用完/)
    await notice.scrollIntoViewIfNeeded()
    await expect(notice).toBeInViewport()
    mark('corrected')
    await capture(p,'team-retry-notice')
  }
  if(redo){
    await click('退回返工')
    const targets=f.getByLabel('退回的任务')
    const report=targets.locator('option').filter({hasText:'依据交接写说明'})
    await expect(report).toHaveCount(1)
    await targets.selectOption({value:(await report.getAttribute('value'))!})
    await f.getByLabel('返工要求').fill('请在说明末尾写明“未补齐缺失项”，保留各组数值和原始引用。')
    await click('确认退回返工')
    await expect(delivery).toContainText('修订依据',{timeout:120_000})
    await wait()
    await expect(delivery).toContainText('执行 2 轮')
    await expect(delivery).toContainText('的返工次数已用完')
    await expect(button(p,'退回返工')).toHaveCount(0)
    await delivery.getByText(/的返工次数已用完/).scrollIntoViewIfNeeded()
    mark('revised')
    await capture(p,'team-'+proofName+'-revised')
  }
  expect(read('applications')[0].data.delivery_state).toBe('submitted')
  await click('验收成果')
  await expect(button(p,'确认验收成果')).toBeDisabled()
  await f.getByRole('checkbox',{name:/我已核对各项成果/}).check()
  const receipt=await delivery.elementHandle()
  await click('确认验收成果')
  await expect(delivery).toHaveAttribute('data-state','accepted')
  mark('accepted')
  await capture(p,'team-'+proofName+'-signed')
  const [record]=read('applications')
  for(const kind of ['projects','applications','teams','graphs'] as const)expect(read(kind)).toHaveLength(1)
  const runs=read('runs')
  await delivery.locator('summary').filter({hasText:'额度与记录'}).click()
  // The kernel now retires temporary workers. This must not tear down the
  // owner's view while inspecting an accepted delivery.
  await expect.poll(()=>read('workers').filter(w=>w.data.enabled).length).toBe(0)
  const [file]=await Promise.all([p.waitForEvent('download'),click('导出匿名排队时序')])
  expect(await receipt.evaluate(node=>node.isConnected)).toBe(true)
  expect(file.suggestedFilename()).toBe('timings.json')
  const raw=readFileSync(await file.path(),'utf8')
  const [version,rows]=JSON.parse(raw) as [number,[number[],number,number,number,number,number,number][]]
  const timings=[version,rows]
  expect(version).toBe(1)
  expect(rows).toHaveLength(runs.length)
  expect(runs.some(run=>raw.includes(run.id))).toBeFalsy()
  const refused=read('reviews').filter(review=>review.data.status==='fail')
  const badRuns=new Set(refused.map(review=>review.data.request.target_run_id))
  expect(rows.filter(r=>r[4]===1)).toHaveLength(runs.filter(run=>
    badRuns.has(run.id)||!['succeeded','yielded'].includes(run.data.state)).length)
  if(!live)expect(badRuns.size).toBe(trial.wrongRows?1:0)
  for(const [i,row] of rows.entries()){
    const [parents,ready,start,end,flag]=row
    expect(row).toHaveLength(7)
    expect([0,1]).toContain(flag)
    expect(ready).toBeGreaterThanOrEqual(i?rows[i-1][1]:0)
    expect(start).toBeGreaterThanOrEqual(ready)
    expect(end).toBeGreaterThanOrEqual(start)
    expect(parents.every(j=>j>=0&&j<i&&rows[j][3]<=ready)).toBe(true)
  }
  const turns=read('turns')
  const executed=turns.filter(t=>t.data.purpose==='execution')
  if(route==='coordinator'){
    const chosen=turns.filter(t=>['dialogue','planning'].includes(t.data.purpose))
    expect(chosen).toHaveLength(5)
    expect(chosen.filter(t=>t.data.purpose==='dialogue').every(t=>t.data.model===nano)).toBeTruthy()
    expect(chosen.filter(t=>t.data.purpose==='planning').every(t=>t.data.provider==='deepseek')).toBeTruthy()
    expect(executed.some(t=>t.data.provider==='deepseek')).toBeTruthy()
  }
  if(live){
    // A rejected first reply is billable. Require a distinct attempt and
    // reconcile its cause against the server evidence in verify_m5.
    expect(runs.length).toBeGreaterThanOrEqual(redo?3:2)
    expect(runs.length).toBeLessThanOrEqual(4)
    expect(executed.length).toBeLessThanOrEqual(8)
    expect(executed.length).toBeGreaterThanOrEqual(redo?6:4)
    for(const run of runs){
      const calls=executed.filter(t=>t.data.run_id===run.id)
      expect(calls.length).toBeGreaterThan(0)
      expect(calls.length).toBeLessThanOrEqual(2)
      if(run.data.state==='succeeded')expect(calls).toHaveLength(2)
    }
  }else expect(executed).toHaveLength(redo||trial.wrongRows?6:4)
  expect(turns.every(t=>t.data.receipt&&t.data.dispatched&&t.data.state==='completed')).toBeTruthy()
  expect(new Set(executed.map(t=>t.data.provider)).size).toBe(single?1:2)
  expect(read('intakes')[0].data.receiver).toBe(route)
  expect(record.data.delivery_state).toBe('accepted')
  expect(errors).toEqual([])
  return {route,reference,checkpoint,timings,planned,requests:turns.length,executed:executed.length,
    providers:[...new Set(executed.map(t=>t.data.provider))],application:record.id,project:read('projects')[0].id,
    proposals:read('proposals').map(p=>p.id),runs:runs.map(r=>r.id),turns:turns.map(t=>t.id),until,
    transport:live?'live':'mock',redo:!!redo,single:!!single,revoke:!!trial.revoke,human:!!trial.human}
}
