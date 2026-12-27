
import {expect,test} from '@playwright/test'
import {button,fresh,read} from './desk'
import {startLocal,fill,sendForReview,dlg,record,capture} from './plan-flow'

test('T28 • incomplete local intake, resume, positioned validation and review',async({page:p})=>{
  test.skip(!fresh,'Requires isolated controller')
  const errors:string[]=[]
  p.on('pageerror',e=>errors.push(e.name))
  const writes:string[]=[],previews:string[]=[]
  p.on('request',req=>{
    const path=new URL(req.url()).pathname
    if(path.endsWith('/preview'))previews.push(req.postDataJSON().type)
    if(path.endsWith('/commands'))writes.push(req.postDataJSON().type)
  })
  await startLocal(p)
  const form=dlg(p)
  await form.getByLabel('委托目标').fill('未完成的目标')
  await button(p,'保存草稿').click()
  await expect(form).toContainText('草稿已保存在本机')
  await capture(p,'draft-first')
  await p.keyboard.press('Escape')
  await p.reload()
  await p.locator('.intake-row').click()
  await expect(form.getByLabel('委托目标')).toHaveValue('未完成的目标')
  await fill(p)
  await form.getByLabel('验收标准 C1').fill('')
  await button(p,'预览手工方案').click()
  await expect(form.getByRole('alert')).toContainText('/criteria/0/text')
  await form.getByLabel('验收标准 C1').fill('计算正确')
  await form.getByLabel('A 依赖 B').check()
  await button(p,'预览手工方案').click()
  await expect(form.getByRole('alert')).toContainText('GRAPH_CYCLE')
  await form.getByLabel('A 依赖 B').uncheck()
  await form.getByLabel('A 覆盖 C1').uncheck()
  await button(p,'预览手工方案').click()
  await expect(form.getByRole('alert')).toContainText('/criteria/0/key')
  await form.getByLabel('A 覆盖 C1').check()
  for(const width of [1440,1280,820,720,390]){
    await p.setViewportSize({width,height:900})
    await expect(button(p,'预览手工方案')).toBeVisible()
    expect(await form.evaluate(el=>el.scrollWidth<=el.clientWidth+1)).toBeTruthy()
    await capture(p,'editor-'+width)
  }
  await p.setViewportSize({width:1280,height:900})
  await sendForReview(p)
  await form.getByText(/^原始委托与修订记录/).click()
  await expect(form).toContainText('未完成的目标')
  await capture(p,'manual-review')
  expect(writes).toEqual(['intake.open','proposal.submit'])
  expect(writes.filter(k=>k==='proposal.submit')).toHaveLength(1)
  expect(previews.filter(k=>k==='proposal.submit')).toHaveLength(4)
  expect(read('intakes')).toHaveLength(1)
  expect(read('connections')).toHaveLength(0)
  expect(errors).toEqual([])
  record('t28',{previews,writes,modelCalls:0,projects:0,executions:0,revision:read('intakes')[0].data.revision})
})
