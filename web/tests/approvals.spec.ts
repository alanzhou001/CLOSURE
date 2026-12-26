import { execFileSync } from 'node:child_process'
import { expect, test } from '@playwright/test'
import type { Evidence, View } from '../src/contract.generated'
import { button, cli, evidence, fresh, nav, pair, read } from './desk'

type Audit = { seq:number, type:string, actor:string, state:string|null }
function fixture(action:'pending'|'dispatch'|'audit'):Audit[] {
  return JSON.parse(execFileSync(process.env.CLOSURE_PYTHON || '../.venv/bin/python',
    ['tests/approval_fixture.py', action], { encoding:'utf8', timeout:60000 })) ?? []
}
const receipts = () => JSON.parse(cli(['receiver'])) as Record<string,Evidence[]>

test('T14 F08 · verify, withdraw and reconcile simulated copies in Chrome', async ({page})=>{
  test.skip(!fresh, 'Requires an isolated empty database.')
  const proof=evidence(page,'approvals')
  const dialog=page.getByRole('dialog')
  const panel=page.locator('.inspector')
  const get=(name:string)=>button(page,name)
  const entry=(text:string)=>page.locator('.workspace .entry').filter({hasText:text})
  const errors:string[]=[]
  const writes:string[]=[]
  const rejected:number[]=[]
  page.on('pageerror',e=>errors.push(e.message))
  page.on('request',r=>{
    if(!r.url().endsWith('/commands'))return
    writes.push(r.postDataJSON().type)
    if(!r.headers()['idempotency-key']||!r.headers()['x-csrf-token'])errors.push('missing write guards')
  })
  cli(['pair'],cli(['issue'])+'\n')
  expect(read('projects')).toHaveLength(0)
  fixture('pending')
  const approvals=read('approvals')
  expect(approvals).toHaveLength(2)
  const withdraw=approvals.find(a=>a.data.summary.includes('withdraw'))!
  const delivery=approvals.find(a=>a.data.summary.includes('delivery'))!
  const current=(approval:View<'approvals'>)=>read('approvals').find(a=>a.id===approval.id)!
  const inspect=async(approval:View<'approvals'>)=>{
    const {object,action_digest,summary}=approval.data
    const {action}=object
    if(action.mode!=='simulated')throw Error('Only local simulator actions are allowed')
    expect(object.scope.kind).toBe('project')
    expect(object.scope.id).toBe(read('projects')[0].id)
    expect(action.target.namespace).toBe('local-simulator')
    expect(object.budget_cap).toEqual([{unit:'calls',amount:1}])
    await entry(summary).click()
    await expect(panel.getByText('本地模拟',{exact:true})).toBeVisible()
    const fields=panel.locator('dl.info')
    for(const field of [object.purpose, object.intent_id, 'local-simulator / '+action.target.slot,
      'simulated_copy · v1','1 calls','project · '+object.scope.id,object.account_refs[0].id,
      '期限',object.tool_binding_hash,object.input_manifest,action_digest]){
      await expect(fields).toContainText(field)
    }
    const params=panel.locator('pre').first()
    expect(JSON.parse(await params.innerText())).toEqual(action.params)
    if(approval.id===withdraw.id)await proof.capture('approvals-summary')
    await get('验证并查看').click()
    await expect(panel.locator('.evidence pre')).toHaveText('abc')
    await expect(panel.locator('.evidence .verified')).toContainText('SHA-256 一致')
  }
  const confirm=async(approval:View<'approvals'>)=>{
    await get('核对并批准').click()
    await expect(dialog).toContainText(approval.data.action_digest)
    await dialog.getByRole('checkbox').check()
    const answer=page.waitForResponse(r=>r.url().endsWith('/commands'))
    await get('批准此动作').click()
    const result=await answer
    expect(result.status()).toBe(200)
    expect(result.request().postDataJSON()).toEqual({
      type:'approval.resolve',expected_version:approval.version,
      payload:{approval_id:approval.id,action_digest:approval.data.action_digest,verdict:'approved'},
    })
    await expect(dialog).toHaveCount(0)
    await expect(get('撤销批准')).toBeVisible()
    expect(current(approval).data.status).toBe('approved')
  }
  const audit=async(type:string)=>{
    const events=panel.locator('details').filter({hasText:'最近事件'})
    await events.locator('summary').click()
    await expect(events).toContainText(type)
  }
  await pair(page)
  await nav(page,'设置').click()
  await get('审批与核对').click()
  await test.step('Verify the copy and cancel the form without committing', async()=>{
    await inspect(withdraw)
    await proof.capture('approvals-source')
    await get('核对并批准').click()
    await dialog.getByRole('checkbox').check()
    await get('取消').click()
    expect(writes).toHaveLength(0)
    expect(current(withdraw).data.status).toBe('pending')
  })
  await test.step('An altered digest receives an actual 409 without consuming the approval', async()=>{
    await get('核对并批准').click()
    await dialog.getByRole('checkbox').check()
    await page.route('**/api/v1/commands',route=>{
      const body=route.request().postDataJSON()
      body.payload.action_digest='0'.repeat(64)
      return route.continue({postData:JSON.stringify(body)})
    },{times:1})
    const response=page.waitForResponse(r=>r.url().endsWith('/commands'))
    await get('批准此动作').click()
    const failure=await response
    rejected.push(failure.status())
    expect(failure.status()).toBe(409)
    expect((await failure.json()).code).toBe('APPROVAL_STALE')
    await expect(dialog.getByRole('alert')).toContainText('状态已变')
    expect(current(withdraw).data.status).toBe('pending')
    await page.keyboard.press('Escape')
  })
  await test.step('Approve then revoke an unconsumed authorization', async()=>{
    await confirm(withdraw)
    await get('撤销批准').click()
    await dialog.getByLabel('操作理由').fill('撤销模拟副本，不再需要派发')
    await dialog.getByRole('button',{name:'撤销批准',exact:true}).click()
    await expect(dialog).toHaveCount(0)
    await expect(entry(withdraw.data.summary)).toContainText('已撤销')
    await audit('approval.changed')
    expect(current(withdraw).data.consumed_by).toBeNull()
    expect(receipts()[withdraw.data.intent_id]).toEqual([])
    await proof.capture('approvals-revoked')
    await get('关闭详情').click()
  })
  await test.step('Observe one delivery, lose its response and settle only the effect', async()=>{
    await inspect(delivery)
    await confirm(delivery)
    fixture('dispatch')
    await expect(entry(delivery.data.summary)).toContainText('已消费')
    await expect(get('撤销批准')).toHaveCount(0)
    await audit('approval.consumed')
    await get('关闭详情').click()
    const [record]=read('reconciliations')
    expect(record.data.unresolved).toBe(1)
    const received=receipts()[delivery.data.intent_id]
    expect(received).toHaveLength(1)
    const [receipt]=received
    await entry('核对单 · '+record.id.slice(0,8)).click()
    await expect(panel).toContainText('尚未核清')
    await expect(panel).toContainText('结果未知')
    await get('逐项核对').click()
    await dialog.getByLabel('核对结论').selectOption('effect_confirmed')
    await dialog.getByLabel('接收凭证 UUID').fill(receipt.id)
    await dialog.getByLabel('凭证 SHA-256').fill('0'.repeat(64))
    await dialog.getByLabel('核对依据').fill('本地独立接收器已确认一次复制')
    const badProof=page.waitForResponse(r=>r.url().endsWith('/preview'))
    await get('预览变更').click()
    const failure=await badProof
    rejected.push(failure.status())
    expect(failure.status()).toBe(422)
    await expect(dialog.getByRole('alert')).toContainText('EVIDENCE_MISMATCH')
    expect(read('reconciliations')[0].data.unresolved).toBe(1)
    await dialog.getByLabel('凭证 SHA-256').fill(receipt.sha256)
    await get('预览变更').click()
    await expect(dialog.locator('.preview')).toContainText('尚未提交')
    expect(read('reconciliations')[0].data.unresolved).toBe(1)
    await proof.capture('approvals-reconcile')
    await get('提交核对').click()
    await expect(dialog).toHaveCount(0)
    await expect(panel).toContainText('已确认')
    await expect(panel).toContainText(receipt.sha256)
    await audit('run.reconciled')
    expect(read('reconciliations')[0].data.unresolved).toBe(0)
    expect(read('runs').find(r=>r.id===record.data.run_id)?.data.state).toBe('unknown')
    expect(receipts()[delivery.data.intent_id]).toEqual(received)
    expect(receipts()[withdraw.data.intent_id]).toEqual([])
    await proof.capture('approvals-verified')
    await get('关闭详情').click()
    await get('预算与预留').click()
    await entry('全局 · calls').click()
    await expect(panel.locator('dl.info > div').filter({hasText:'其中未结'}).locator('dd')).toHaveText('1')
  })
  const events=fixture('audit')
  expect(events.filter(e=>e.actor==='owner'&&e.state==='revoked')).toHaveLength(1)
  expect(events.filter(e=>e.type==='approval.consumed')).toHaveLength(1)
  expect(events.some(e=>e.type==='run.reconciled'&&e.actor==='owner')).toBe(true)
  expect(errors).toEqual([])
  const states=read('approvals')
  const ledger=receipts()
  proof.finish({writes,events,mode:'simulated',rejected,cancelWrites:0,
    copies:states.map(a=>({summary:a.data.summary,state:a.data.status,deliveries:ledger[a.data.intent_id].length})),
    unresolved:read('reconciliations')[0].data.unresolved,unsettled:read('budgets')[0].data.unsettled})
})
