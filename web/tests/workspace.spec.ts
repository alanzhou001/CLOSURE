import { test, expect } from '@playwright/test'
import { readFileSync } from 'node:fs'
import { button, cli, evidence, fresh, nav, pair, read } from './desk'

test('Read-only · pair with an existing local controller', async ({page})=>{
  test.skip(fresh||!process.env.CLOSURE_PAIRING_TOKEN,'Supply a one-time pairing token to inspect an existing service.')
  await pair(page,process.env.CLOSURE_PAIRING_TOKEN)
  for(const section of ['空间','知识','运行','设置','智能体','首页']){
    await nav(page,section).press('Enter')
    await expect(nav(page,section)).toHaveAttribute('aria-current','page')
  }
})

test('T14 / T15 · empty instance, revisions, receipts, both diagrams and keyboard',async({page})=>{
  test.skip(!fresh,'Requires an isolated empty instance.')
  const proof=evidence(page,'workspace')
  const checkpoints:Record<string,unknown>[]=[]
  const errors:string[]=[]
  page.on('pageerror',e=>errors.push(e.message))
  let writes=0
  page.on('request',request=>{
    const path=new URL(request.url()).pathname
    if(path.endsWith('/commands')){
      writes++
      if(!request.headers()['idempotency-key']||!request.headers()['x-csrf-token'])errors.push('missing write protection')
    }
  })
  cli(['pair'],cli(['issue'])+'\n')
  expect(read('spaces')).toHaveLength(0)
  const get=(name:string)=>button(page,name)
  const dialog=page.getByRole('dialog')
  const close=async()=>{if(await get('关闭详情').count())await get('关闭详情').click()}
  const preview=async()=>{
    const before=writes
    await get('预览变更').press('Enter')
    await expect(dialog.locator('.preview')).toContainText('尚未提交')
    expect(writes).toBe(before)
  }
  await test.step('Home provisions a simulated workspace and a separate local worker',async()=>{
    await pair(page,process.env.CLOSURE_PAIRING_TOKEN)
    await proof.capture('empty')
    await get('配置科研复现').press('Enter')
    await get('创建复现环境').click()
    await expect(dialog).toHaveCount(0,{timeout:20000})
    await expect(page.locator('.fraction b')).toHaveText('0')
    const workers=read('workers')
    expect(workers).toHaveLength(1)
    cli(['attach',workers[0].id])
  })
  for(const revision of [1,2]) {
    await test.step('Propose CSV v'+revision+' and verify knowledge',async()=>{
      await nav(page,'知识').press('Enter')
      if(revision===1) await get('导入材料').click()
      else{
        await page.locator('.entry').filter({hasText:'当前版本'}).first().click()
        await get('修订知识').click()
      }
      const path=`../examples/m1-reproduction/v${revision}.csv`
      await dialog.locator('input[type=file]').setInputFiles(path)
      await expect(dialog.getByLabel('知识正文')).toHaveValue(readFileSync(path,'utf8'))
      await get(revision===1?'导入并提议':'提议新版本').click()
      await expect(dialog).toHaveCount(0)
      await close()
      cli(['tick'])
      await expect(page.locator('.entry').filter({hasText:'当前版本'}).first()).toContainText('v'+revision)
      await nav(page,'首页').click()
      await expect(page.locator('.fraction b')).toHaveText('0')
    })
    await test.step('Edit graph and confirm revision '+revision,async()=>{
      await nav(page,'空间').click()
      await get('编辑任务图').press('Enter')
      await get('填入 A → B '+(revision===1?'草稿':'后继')).press('Enter')
      await expect(dialog.locator('.react-flow__node')).toHaveCount(2)
      if(revision===1){
        await dialog.getByLabel('起点').selectOption('new:B')
        await dialog.getByLabel('终点').selectOption('new:A')
        await get('添加依赖').press('Enter')
        await get('预览变更').click()
        await expect(dialog.getByRole('alert')).toBeVisible()
        await expect(page.locator('.toast')).toHaveCount(0)
        expect(read('tasks')).toHaveLength(0)
        await get('删除依赖').last().press('Enter')
      }else{
        await dialog.getByLabel('确认 A 的直接输入').check()
        await dialog.getByLabel('确认 B 的直接输入').check()
      }
      await preview()
      expect(read('tasks')).toHaveLength(2*(revision-1))
      if(revision===1)await proof.capture('preview')
      await get('提交任务图').click()
      await expect(dialog).toHaveCount(0)
      await close()
      await expect(page.locator('.react-flow__node')).toHaveCount(2)
      await expect(page.locator('.react-flow__edge')).toHaveCount(1)
      await expect(page.locator('.entry').filter({hasText:'计算样本均值'})).toHaveCount(1)
      await expect(page.locator('.entry strong').filter({hasText:/^生成可追溯报告$/})).toHaveCount(1)
      await proof.capture('graph-v'+revision)
      await nav(page,'首页').click()
      cli(['tick','--until-idle'])
      await expect(page.locator('.fraction b')).toHaveText('2',{timeout:20000})
      await expect(page.locator('.account').filter({hasText:'/ 10 calls'}).locator('.amount b')).toHaveText(String(2*revision))
      expect(read('missions')[0].data.accepted_keys.sort()).toEqual(['calculation','traceability'])
      const stale=read('tasks').filter(t=>t.data.stale).length
      expect(stale).toEqual(2*(revision-1))
      const {settled,reserved,unsettled}=read('budgets').find(r=>r.data.scope.kind==='project')!.data
      expect([settled,reserved,unsettled]).toEqual([2*revision,0,0])
      checkpoints.push({revision,stale,settled,reserved,unsettled,accepted:await page.locator('.fraction b').innerText()})
      await proof.capture('home-v'+revision)
    })
  }

  await test.step('Trace an accepted task through its review, evidence and settlement',async()=>{
    await nav(page,'运行').press('Enter')
    await get('评审').press('Enter')
    const review=page.locator('.workspace .entry').filter({hasText:/检查覆盖 .*图 r2/}).first()
    await expect(review).toContainText('通过')
    await review.click()
    await expect(page.locator('.inspector')).toContainText('证据清单')
    await close()
    await get('产物').press('Enter')
    const oracle=JSON.parse(readFileSync('../examples/m1-reproduction/oracle.json','utf8')).v2
    const result=read('artifacts').find(r=>r.data.sha256===oracle.B_sha256)!
    await page.locator('.workspace .entry').filter({hasText:result.id.slice(0,8)}).click()
    await get('验证并查看').click()
    await expect(page.locator('.evidence pre')).toHaveText(oracle.B)
    await expect(page.locator('.evidence small')).toHaveText(oracle.B_sha256)
    await proof.capture('report')
    await close()
    await get('执行').press('Enter')
    await page.locator('.workspace .entry').first().click()
    await expect(page.locator('.inspector')).toContainText('租约截止')
    await close()
    await get('决策').click()
    await page.locator('.workspace .entry').first().click()
    await expect(page.locator('.inspector')).toContainText('候选与排除')
    await close()
    await nav(page,'设置').press('Enter')
    await get('预算与预留').click()
    await page.locator('.entry').filter({hasText:'项目 · calls'}).click()
    await expect(page.locator('.inspector')).toContainText('未结')
    await close()
    await nav(page,'智能体').press('Enter')
    await page.locator('.agent').press('Enter')
    await expect(page.locator('.inspector')).toContainText('复现作者')
    await close()
  })
  await test.step('A rejected write has no optimistic success state',async()=>{
    await nav(page,'空间').click()
    await get('团队图').click()
    await get('新建团队').click()
    await dialog.getByLabel('名称').fill('复核组')
    await page.route('**/api/v1/commands',route=>route.continue({
      headers:{...route.request().headers(),'x-csrf-token':'invalid-test-header'},
    }),{times:1})
    const denied=page.waitForResponse(r=>r.url().endsWith('/commands'))
    await get('确认提交').click()
    expect((await denied).status()).toBe(403)
    await expect(dialog.getByRole('alert')).toContainText('访问受限')
    await expect(page.locator('.toast')).toHaveCount(0)
    expect(read('teams')).toHaveLength(0)
    await proof.capture('denied')
    await page.keyboard.press('Escape')
  })
  await test.step('Create two teams, share a member, change stewardship and reject stale edits',async()=>{
    for(const [i,name] of ['复核组','统计组'].entries()){
      await get('新建团队').press('Enter')
      await dialog.getByLabel('名称').fill(name)
      await get('确认提交').press('Enter')
      const team=page.locator('.workspace .entry').filter({hasText:name})
      await team.press('Enter')
      await get('添加成员').press('Enter')
      const agent=dialog.locator('select[name=agent]')
      if(i===0)await agent.selectOption({index:1})
      else {await agent.focus();await agent.press('End');await agent.press('Tab')}
      await preview()
      await get('加入团队').press('Enter')
      await expect(dialog).toHaveCount(0)
      await expect(get('移出成员')).toBeVisible()
      await expect(page.locator('.react-flow__edge')).toHaveCount(i+1)
      await close()
    }
    await page.locator('.react-flow__node').filter({hasText:'复核组'}).click()
    await get('设置负责人').click()
    await dialog.getByLabel('负责人').selectOption({index:1})
    await preview()
    await get('确认提交').click()
    await expect(dialog).toHaveCount(0)
    await expect(page.locator('.inspector .info')).toContainText('复现助手')
    await proof.capture('teams')
    await get('解散团队').click()
    await preview()
    const other=await page.context().newPage()
    await other.goto('/',{waitUntil:'domcontentloaded'})
    await nav(other,'空间').click()
    await button(other,'团队图').click()
    await other.locator('.workspace .entry').filter({hasText:'复核组'}).click()
    await button(other,'设置负责人').click()
    await other.getByRole('dialog').getByLabel('负责人').selectOption({index:0})
    await button(other,'预览变更').click()
    await button(other,'确认提交').click()
    await expect(other.getByRole('dialog')).toHaveCount(0)
    await other.close()
    const conflict=page.waitForResponse(r=>r.url().endsWith('/commands'))
    await get('确认解散团队').click()
    expect((await conflict).status()).toBe(409)
    await expect(dialog.getByRole('alert')).toContainText('状态已变')
    await proof.capture('conflict')
    await expect(page.locator('.toast')).toHaveCount(0)
    await page.keyboard.press('Escape')
    await get('解散团队').click()
    await preview()
    await get('确认解散团队').click()
    await expect(page.locator('.react-flow__edge')).toHaveCount(1)
    await get('重新打开').click()
    await preview()
    await get('确认重新打开').click()
    await expect(dialog).toHaveCount(0)
    await expect(get('移出成员')).toHaveCount(0)
    await expect(page.locator('.react-flow__edge')).toHaveCount(1)
    const active=read('teams').flatMap(t=>t.data.members.filter(m=>!m.left_at).map(()=>t.data.name))
    expect(active).toEqual(['统计组'])
  })
  await test.step('Pause through Home and resume through CLI',async()=>{
    await nav(page,'首页').click()
    await get('全局暂停').click()
    await get('确认全局暂停').click()
    await expect(get('恢复调度')).toBeVisible()
    expect(JSON.parse(cli(['status'])).data.paused).toBe(true)
    cli(['resume'])
    await expect(get('全局暂停')).toBeVisible()
    await page.reload({waitUntil:'domcontentloaded'})
    await expect(page.locator('.fraction b')).toHaveText('2')
    expect(read('runs')).toHaveLength(4)
  })

  expect(errors).toEqual([])
  proof.finish({checkpoints,writes,sections:6,graphs:2,sharedTeams:2,failedRequests:[403,409],
    cycleRejected:true,previewWrites:0,browserPause:true,cliResume:true,consoleErrors:errors.length})
})
