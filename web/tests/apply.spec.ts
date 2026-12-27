
import {expect,test} from '@playwright/test'
import {button,cli,fresh,read} from './desk'
import {startLocal,fill,sendForReview,dlg,record,capture} from './plan-flow'

test('T30 • lost approval response, one idempotent receipt and real local execution',async({page:p})=>{
  test.skip(!fresh,'Requires isolated controller')
  const errors:string[]=[],ids:string[]=[],submitted:string[]=[]
  p.on('pageerror',e=>errors.push(e.name))
  await startLocal(p)
  await fill(p)
  let dropped=false
  await p.route('**/intakes/*',route=>{
    if(!dropped&&route.request().method()==='GET'&&submitted.length===1){
      dropped=true
      return route.abort('connectionfailed')
    }
    return route.continue()
  })
  await p.route('**/commands',async route=>{
    const request=route.request()
    if(request.postDataJSON().type==='proposal.create')submitted.push(request.headers()['idempotency-key'])
    if(request.postDataJSON().type==='proposal.approve_apply'){
      ids.push(request.headers()['idempotency-key'])
      if(ids.length===1){
        const response=await route.fetch()
        expect(response.status()).toBe(200)
        return route.abort('connectionfailed')
      }
    }
    return route.continue()
  })
  await sendForReview(p,true)
  expect(dropped).toBe(true)
  expect(submitted).toHaveLength(2)
  expect(new Set(submitted).size).toBe(1)
  expect(read('intakes')).toHaveLength(1)
  await button(p,'核对建项范围').click()
  const approve=button(p,'批准并建项')
  await expect(approve).toBeDisabled()
  expect(read('applications')).toHaveLength(0)
  expect(read('projects')).toHaveLength(0)
  await dlg(p).getByRole('checkbox').check()
  await capture(p,'approve')
  await approve.click()
  await expect(button(p,'核对原请求')).toBeVisible()
  expect(read('projects')).toHaveLength(1)
  await button(p,'核对原请求').click()
  await expect(dlg(p)).toContainText('已批准并建项')
  await expect(dlg(p)).toContainText('尚未完成')
  expect(ids).toHaveLength(2)
  expect(new Set(ids).size).toBe(1)
  const receipts=read('applications')
  expect(receipts).toHaveLength(1)
  expect(receipts[0].data.project_id).toBe(read('projects')[0].id)
  expect(receipts[0].data.digest).toBe(read('proposals')[0].data.digest)
  expect(read('workers')).toHaveLength(1)
  expect(read('participations')).toHaveLength(1)
  expect(read('runs')).toHaveLength(0)
  await capture(p,'applied')
  cli(['tick','--until-idle'])
  await expect(dlg(p)).toContainText('已完成')
  await expect(dlg(p).locator('.pill.succeeded')).toHaveCount(2)
  expect(read('tasks').map(t=>t.data.state)).toEqual(['succeeded','succeeded'])
  expect(read('runs')).toHaveLength(2)
  expect(read('missions')[0].data.complete).toBeTruthy()
  expect(read('approvals')).toHaveLength(0)
  expect(read('effects')).toHaveLength(0)
  expect(read('turns')).toHaveLength(0)
  await capture(p,'local-verified')
  await button(p,'查看执行详情').click()
  await expect(dlg(p)).toHaveCount(0)
  await expect(p.locator('.project-select select')).toHaveValue(receipts[0].data.project_id)
  expect(errors).toEqual([])
  record('t30',{readRecovery:submitted.length,requests:ids.length,keys:new Set(ids).size,receipts:receipts.length,projects:1,runs:2,verified:2,modelCalls:0,effects:0})
})
