
import {expect,type Page} from '@playwright/test'
import {join} from 'node:path'
import {writeFileSync} from 'node:fs'
import {button,nav,cli,pair,read} from './desk'
import {prepare} from './chat-flow'
import {addKey,allow,assign,connect} from './model-flow'

export const goal='请统计所附样本并给出可追溯短报告。统计口径待确认，请先问我。'
export const answer='对 x 列计算算术平均数，保留一位小数，同时报告样本数与和。'
export const comment='保留我修改的项目名，并在任务 B 中注明均值来自 A。'
export const revised='均值复核（修订）'
export const material={name:'sample.csv',mimeType:'text/csv',buffer:Buffer.from('x\n1\n2\n9\n')}
export const dlg=(p:Page)=>p.getByRole('dialog')
export const root=process.env.CLOSURE_EVIDENCE
export async function capture(p:Page,stage:string){
  if(!root)return
  await expect(p.locator('input[name=token],input[type=password]')).toHaveCount(0)
  await p.screenshot({path:join(root,'m4-'+stage+'.png'),animations:'disabled'})
}
export function record(name:string,data:object){
  if(root)writeFileSync(join(root,name+'-ui.json'),JSON.stringify({status:'passed',...data},null,2)+'\n')
}
export async function startLocal(p:Page){
  cli(['pair'],cli(['issue'])+'\n')
  await p.emulateMedia({reducedMotion:'reduce'})
  await pair(p)
  await button(p,'新建委托').click()
  await expect(dlg(p).getByLabel('委托目标')).toBeVisible()
}
export async function fill(p:Page){
  await dlg(p).getByLabel('委托目标').fill('计算均值并输出可核对的报告')
  await dlg(p).getByLabel('项目名称').fill('离线均值复核')
  await dlg(p).locator('input[type=file]').setInputFiles(material)
  await expect(button(p,'移除材料')).toBeVisible()
  await button(p,'标准与任务').click()
  await button(p,'均值与报告').click()
}
export async function sendForReview(p:Page,missedRead=false){
  await button(p,'预览手工方案').click()
  await expect(button(p,'提交方案审核')).toBeEnabled()
  expect(read('proposals')).toHaveLength(0)
  await button(p,'提交方案审核').click()
  if(missedRead){
    await expect(button(p,'核对原请求')).toBeVisible()
    expect(read('proposals')).toHaveLength(1)
    await button(p,'核对原请求').click()
  }
  await expect(button(p,'核对建项范围')).toBeEnabled()
  await expect(dlg(p)).toContainText('方案 v1')
  expect(read('proposals').map(r=>r.data.state)).toEqual(['pending'])
  for(const kind of ['projects','runs','turns'] as const)expect(read(kind)).toHaveLength(0)
}
export async function ask(p:Page,scope=dlg(p)){
  await button(p,'预览拟案请求').click()
  await expect(scope).toContainText('本次发送的内容')
  await expect(scope).toContainText('sample.csv')
  await expect(scope).not.toContainText('PRIVATE_OTHER')
  await expect(scope.locator('.plan-message').last()).not.toContainText('SCOPE_CHAT_ONLY')
  await expect(button(p,'确认发送一次')).toBeEnabled()
  await button(p,'确认发送一次').click()
}
export async function planFlow(p:Page,baseURL?:string,live=false){
  const errors=await prepare(p,baseURL,true,true)
  if(!live)await addKey(p)
  else await expect(p.locator('.credential-list')).toContainText('本机已有凭据')
  await allow(p,16,'0.20')
  await connect(p,'规划连接',16,'0.20')
  await assign(p,'青桐','规划连接')
  await nav(p,'首页').click()
  await button(p,'新建委托').click()
  await button(p,'总协调者').click()
  const form=dlg(p)
  await form.getByLabel('委托目标').fill(goal)
  await form.getByLabel('新空间名称').fill('研究')
  await form.locator('input[type=file]').setInputFiles(material)
  await expect(button(p,'移除材料')).toBeVisible()
  await ask(p)
  await expect(form.getByLabel('补充口径')).toBeVisible({timeout:60_000})
  expect(read('proposals')).toHaveLength(0)
  expect(read('projects')).toHaveLength(0)
  await capture(p,'plan-question')
  await form.getByLabel('补充口径').fill(answer)
  await ask(p)
  await expect(button(p,'核对建项范围')).toBeEnabled({timeout:60_000})
  await expect(form).toContainText('方案 v1')
  await expect(form).toContainText('计算正确')
  await expect(form).toContainText('报告可追溯')
  await form.getByText('可选方法与排除原因').click()
  await expect(form).toContainText('没有外部动作授权')
  await capture(p,'plan-v1')
  await button(p,'编辑与退回').click()
  await form.getByLabel('项目名称').fill(revised)
  await form.getByLabel('退回意见').fill(comment)
  await button(p,'确认退回').click()
  await expect(button(p,'预览拟案请求')).toBeEnabled()
  expect(read('proposals')[0].data.state).toBe('returned')
  await ask(p)
  await expect(button(p,'核对建项范围')).toBeEnabled({timeout:60_000})
  await expect(form).toContainText('方案 v2')
  await expect(form).toContainText(revised)
  await expect(form).toContainText(comment)
  await expect(form.locator('.intake-editor > .plan-callout code[title="/project_name"]')).toBeVisible()
  const diff=form.locator('.plan-diff').filter({hasText:'项目名称'})
  await expect(diff.locator('ins')).toHaveText(revised)
  await expect(diff.locator('del')).not.toHaveText(revised)
  await capture(p,'plan-diff')
  await form.getByText(/^规划账单/).click()
  await expect(form).toContainText('3 次 · 占用 $0.015')
  await capture(p,'plan-v2')
  await p.keyboard.press('Escape')
  await p.reload()
  await p.locator('.intake-row').filter({hasText:revised}).click()
  await expect(form).toContainText('方案 v2')
  await form.getByText(/^原始委托与修订记录/).click()
  await form.getByLabel('查看历史方案').selectOption({index:2})
  await expect(form).toContainText('只读 · v1')
  const props=read('proposals').sort((a,b)=>a.data.number-b.data.number)
  const turns=read('turns')
  expect(props.map(r=>r.data.state)).toEqual(['returned','pending'])
  expect(props[0].data.digest).not.toEqual(props[1].data.digest)
  expect(turns.filter(t=>t.data.purpose==='planning')).toHaveLength(3)
  expect(turns.every(t=>t.data.dispatched&&t.data.receipt&&t.data.state==='completed')).toBeTruthy()
  for(const kind of ['projects','tasks','runs','effects','approvals','applications'] as const)expect(read(kind)).toHaveLength(0)
  await p.keyboard.press('Escape')
  await nav(p,'设置').click()
  await assign(p,'观澜','规划连接')
  await nav(p,'Agents').click()
  await button(p,'查看观澜的身份').click()
  await button(p,'交由此人拟案').click()
  await otherRoute(p,'agent','指定智能体',2)
  await nav(p,'Space').click()
  await button(p,'新建空间').click()
  await p.locator('dialog input[name=name]').fill('科研')
  await p.locator('dialog button[type=submit]').click()
  await expect(form).toHaveCount(0)
  await p.getByRole('button',{name:/^科研/}).first().click()
  await button(p,'指定接收人').click()
  const value=await form.locator('option').filter({hasText:'观澜'}).getAttribute('value')
  await form.locator('select').selectOption({value:value!})
  await button(p,'保存接收人').click()
  await expect(button(p,'交给空间负责人')).toBeEnabled()
  await button(p,'在此空间拟案').click()
  await otherRoute(p,'space','空间负责人',3)
  expect(read('intakes').map(r=>r.data.receiver).sort()).toEqual(['agent','coordinator','space'])
  expect(read('proposals').map(r=>r.data.state).sort()).toEqual(['pending','pending','pending','returned'])
  const final=read('turns')
  expect(final.filter(t=>t.data.purpose==='planning')).toHaveLength(7)
  expect(final.every(t=>t.data.dispatched&&t.data.receipt&&t.data.state==='completed')).toBeTruthy()
  for(const kind of ['projects','tasks','runs','effects','approvals','applications'] as const)expect(read(kind)).toHaveLength(0)
  expect(errors).toEqual([])
  return {transport:live?'deepseek':'mock',plans:4,clarifications:3,planningCalls:7,probes:1,executionCalls:0,
    changedName:true,commentRetained:true,history:true}
}

async function otherRoute(p:Page,mode:'agent'|'space',label:string,before:number){
  const form=dlg(p)
  await expect(button(p,label)).toHaveAttribute('aria-pressed','true')
  await expect(form.locator('.route-note strong')).toHaveText('观澜')
  await form.getByLabel('委托目标').fill(goal)
  await form.locator('input[type=file]').setInputFiles(material)
  await expect(button(p,'移除材料')).toBeVisible()
  await ask(p)
  await expect(form.getByLabel('补充口径')).toBeVisible({timeout:60_000})
  expect(read('proposals')).toHaveLength(before)
  await capture(p,'plan-'+mode+'-question')
  await form.getByLabel('补充口径').fill(answer)
  await ask(p)
  await expect(button(p,'核对建项范围')).toBeEnabled({timeout:60_000})
  await expect(form).toContainText('方案 v1')
  await expect(form).toContainText('计算正确')
  await expect(form).toContainText('报告可追溯')
  await capture(p,'plan-'+mode+'-v1')
  await p.keyboard.press('Escape')
  await expect(form).toHaveCount(0)
}
