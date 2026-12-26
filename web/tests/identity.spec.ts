import { test, expect } from '@playwright/test'
import { button, cli, evidence, fresh, nav, pair, read } from './desk'
import type { CommandResult } from '../src/contract.generated'

test('T14 · F02 identity versions, model override and F06 versioned messages',async({page})=>{
  test.skip(!fresh,'Requires an isolated empty instance.')
  const proof=evidence(page,'identity')
  const dialog=page.getByRole('dialog')
  const inspector=page.locator('.inspector')
  const click=(name:string)=>button(page,name).click()
  const go=(name:string)=>nav(page,name).press('Enter')
  const errors:string[]=[]
  page.on('pageerror',e=>errors.push(e.message))
  const keys:string[]=[]
  let writes=0
  page.on('request',r=>{
    if(!r.url().endsWith('/commands'))return
    writes++
    if(r.postDataJSON().type==='message.send')keys.push(r.headers()['idempotency-key'])
  })
  const preview=async()=>{
    const before=writes
    await button(page,'预览变更').press('Enter')
    await expect(dialog.locator('.preview')).toContainText('尚未提交')
    expect(writes).toBe(before)
  }
  const submit=async(label='确认提交')=>{
    await click(label)
    await expect(dialog).toHaveCount(0)
  }

  cli(['pair'],cli(['issue'])+'\n')
  expect(read('spaces')).toHaveLength(0)
  expect(read('capabilities')).toHaveLength(0)
  await pair(page)
  await test.step('Register both simulated models before the runtime probes them',async()=>{
    await go('设置')
    await click('模拟能力')
    for(const [alias,config] of [['primary','fake.model'],['alternate','fake.fallback']]){
      await click('登记能力')
      await dialog.getByLabel('能力类别').selectOption('model')
      await dialog.getByLabel('别名').fill(alias)
      await dialog.locator('[name=config]').selectOption(config)
      await preview()
      await submit()
      await expect(page.locator('.workspace .entry').filter({hasText:alias})).toHaveCount(1)
    }
  })
  const ids:Record<string,string>=JSON.parse(cli(['setup']))
  cli(['attach',ids.worker])
  const path='../examples/m1-reproduction/v1.csv'
  const input=JSON.parse(cli(['artifact','import',ids.project,path]))
  cli(['knowledge','propose',ids.project,path,input.id])
  cli(['tick'])
  await page.reload({waitUntil:'domcontentloaded'})
  await expect(page.locator('.bar .status')).toHaveText('已同步')
  const capabilities=read('capabilities')
  const primary=capabilities.find(c=>c.data.alias==='primary')!.id
  const alternate=capabilities.find(c=>c.data.alias==='alternate')!.id
  const name='统计助手'
  const agent=page.locator('.agent').filter({hasText:name})
  await test.step('Create an agent through the editor with runtime and model selection',async()=>{
    await go('智能体')
    await click('新建智能体')
    await dialog.getByLabel('名称').fill(name)
    await dialog.getByLabel('角色').fill('统计作者')
    await dialog.getByLabel('工作目标').fill('复现样本均值')
    await dialog.getByLabel('执行说明').fill('只使用项目核验过的文件')
    await dialog.getByLabel('运行时').selectOption(ids.runtime)
    await dialog.getByLabel('策略').selectOption(ids.policy)
    await dialog.locator('[name=model]').selectOption(primary)
    await preview()
    expect(read('agents')).toHaveLength(1)
    await submit('创建智能体')
    await expect(agent).toContainText('统计作者')
    await agent.press('Enter')
    await expect(inspector).toContainText('primary')
  })
  const actor=read('agents').find(r=>r.data.name===name)!
  const original=read('agent_specs').find(r=>r.id===actor.data.current_spec_id)!
  expect(original.data.spec).toMatchObject({role:'统计作者',runtime_id:ids.runtime,model_id:primary})
  expect(read('grants').filter(r=>r.data.principal_id===actor.id)).toHaveLength(0)
  await test.step('Grant the new identity only the operations used in the two tasks',async()=>{
    const grants:[string,string[]][]=[
      [ids.runtime,['runtime.execute']],
      [ids.policy,['context.read','knowledge.read','artifact.read','artifact.upload']],
      [primary,['model.invoke']],[alternate,['model.invoke']],
    ]
    for(const [cap,actions] of grants){
      await click('添加授权')
      await expect(dialog.getByLabel('被授权身份')).toHaveValue(actor.id)
      await dialog.getByRole('combobox',{name:'能力',exact:true}).selectOption(cap)
      for(const action of actions)await dialog.getByRole('checkbox',{name:action,exact:true}).check()
      await preview()
      await submit()
    }
    expect(read('grants').filter(r=>r.data.principal_id===actor.id)).toHaveLength(grants.length)
  })
  await test.step('Only A uses the override; B keeps the shared default',async()=>{
    await go('空间')
    await click('编辑任务图')
    await click('填入 A → B 草稿')
    const assigned=dialog.getByLabel('执行者')
    await assigned.nth(0).selectOption(actor.id)
    await assigned.nth(1).selectOption(actor.id)
    await dialog.getByLabel('单次模型覆盖').first().selectOption(alternate)
    await preview()
    const previewText=await dialog.locator('.preview pre').textContent()
    const draft=JSON.parse(previewText!).command.payload
    expect(draft.add_tasks.map((row:{model_override_id:string|null})=>row.model_override_id)).toEqual([alternate,null])
    expect(read('tasks')).toHaveLength(0)
    await submit('提交任务图')
    await go('首页')
    cli(['tick','--until-idle'])
    await expect(page.locator('.fraction b')).toHaveText('2')
  })
  const runs=read('runs')
  const tasks=read('tasks')
  expect(runs).toHaveLength(2)
  for(const run of runs){
    const task=tasks.find(t=>t.id===run.data.task_id)!
    expect(run.data).toMatchObject({agent_id:actor.id,spec_id:original.id,state:'succeeded',
      model_id:task.data.criteria.includes('计算正确')?alternate:primary})
  }
  const ledger=read('budgets')
  expect(ledger.find(row=>row.id===ids.author_budget)?.data.settled).toBe(2)

  await test.step('Revise the role and compare current and historical specifications',async()=>{
    await go('智能体')
    await agent.click()
    await click('修订规格')
    await dialog.getByLabel('角色').fill('报告作者')
    await preview()
    await submit('保存新规格')
    await expect(agent).toContainText('报告作者')
    await expect(inspector).toContainText(name+' · v2')
    const specs=read('agent_specs').filter(r=>r.data.agent_id===actor.id)
    expect(specs).toHaveLength(2)
    expect(specs.find(r=>r.id===original.id)).toEqual(original)
    expect(specs.find(r=>r.id!==original.id)?.data.spec).toMatchObject({role:'报告作者',model_id:primary})
    await proof.capture('identity-history')
    await go('运行')
    await click('执行')
    await page.locator('.workspace .entry').first().press('Enter')
    await expect(inspector).toContainText(name+' · v1')
    expect(read('runs')).toEqual(runs)
  })

  const material=read('knowledge_versions').find(r=>r.data.status==='accepted')!
  const replayCursors:number[]=[]
  const bodies=['请核对固定输入','已共享本次复现依据']
  await go('空间')
  await click('团队图')
  for(const [idx,mode] of ['direct','channel'].entries()){
    await test.step('Replay a committed '+mode+' message after its response is lost',async()=>{
      await click('新消息')
      await dialog.getByLabel('消息类型').selectOption(mode)
      if(mode==='direct')await dialog.getByLabel('收件人').selectOption(actor.id)
      else await dialog.getByRole('textbox',{name:'频道',exact:true}).fill('reports')
      await dialog.getByLabel('正文').fill(bodies[idx])
      await dialog.getByLabel('版本引用').selectOption(material.id)
      let first:CommandResult|undefined
      // Drop only the HTTP response after a real commit. Retrying through the
      // same dialog must not create another message or emit another event.
      await page.route('**/api/v1/commands',async route=>{
        const response=await route.fetch()
        expect(response.status()).toBe(200)
        first=await response.json()
        await route.abort('connectionfailed')
      },{times:1})
      await click('发送消息')
      await expect(dialog.getByRole('alert')).toContainText('提交结果尚未确认')
      await expect(dialog.getByLabel('正文')).toHaveValue(bodies[idx])
      await expect(page.locator('.toast')).toHaveCount(0)
      const retried=page.waitForResponse(r=>r.url().endsWith('/commands'))
      await submit('发送消息')
      expect(await (await retried).json()).toEqual(first)
      const cursor=JSON.parse(cli(['status'])).cursor
      expect(cursor).toBe(first!.cursor)
      replayCursors.push(cursor)
      expect(keys[2*idx]).toBeTruthy()
      expect(keys[2*idx+1]).toBe(keys[2*idx])
      const messages=read('messages')
      expect(messages).toHaveLength(idx+1)
      expect(messages.find(m=>m.id===first!.resource.id)?.data).toMatchObject({
        project_id:ids.project,recipient_id:idx===0?actor.id:null,channel:idx===0?null:'reports',
        body:bodies[idx],refs:[{kind:'knowledge_version',id:material.id,version:material.version}],
      })
      const entry=page.locator('.workspace .entry').filter({hasText:bodies[idx]})
      await expect(entry).toHaveCount(1)
      await entry.click()
      await expect(inspector).toContainText(idx===0?name:'reports')
      await expect(inspector.locator('.entry')).toContainText('知识版本 · v'+material.version)
      await click('关闭详情')
    })
  }
  expect(new Set(keys).size).toBe(2)
  await expect(page.locator('.react-flow__edge')).toHaveCount(2)
  await expect(page.locator('.diagram')).toContainText('直接消息')
  await expect(page.locator('.diagram')).toContainText('频道消息')
  await proof.capture('identity-messages')
  expect(read('runs')).toEqual(runs)
  expect(read('budgets')).toEqual(ledger)

  const states:string[]=[]
  await test.step('Pause, resume and archive without losing the old run bindings',async()=>{
    await go('智能体')
    await agent.click()
    for(const [verb,label,state] of [['暂停','已暂停','paused'],['启用','就绪','ready'],['归档','已归档','archived']]){
      await click(verb)
      await preview()
      await submit('确认'+verb)
      await expect(agent).toContainText(label)
      const changed=read('agents').find(a=>a.id===actor.id)!
      expect(changed.data.state).toBe(state)
      states.push(changed.data.state)
    }
    await expect(button(page,'修订规格')).toHaveCount(0)
    expect(read('runs')).toEqual(runs)
    await proof.capture('identity-archived')
  })
  const messages=read('messages')
  expect(messages).toHaveLength(2)
  expect(errors).toEqual([])
  proof.finish({states,originalRevision:original.data.revision,retainedRuns:runs.length,
    overrides:runs.filter(r=>r.data.model_id===alternate).length,
    messageAttempts:keys.length,replayCursors,messages:messages.length,versionedRefs:messages.map(m=>m.data.refs.length)})
})
