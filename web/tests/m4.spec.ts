import {execFileSync} from 'node:child_process'
import {writeFileSync} from 'node:fs'
import {join} from 'node:path'
import {test,expect,type Page} from '@playwright/test'
import {button,nav,pair,cli,read,fresh} from './desk'

async function createPerson(page:Page, name:string, chief=false) {
  await button(page, '新建长期身份').click()
  const dlg=page.getByRole('dialog')
  await dlg.getByLabel('显示名称').fill(name)
  await dlg.getByLabel('职责').fill('解答问题')
  if(chief)await dlg.getByLabel('总协调者').check()
  await button(page,'保存身份').click()
  await expect(dlg).toHaveCount(0)
}

test('T25 • identity and space without pre-existing projects',async({page,baseURL})=>{
  test.skip(!fresh,'Requires isolated controller')
  const root=process.env.CLOSURE_EVIDENCE
  const errors:string[]=[]
  page.on('pageerror',err=>errors.push(err.message))
  await page.route('**/*',route=>{
    if(new URL(route.request().url()).origin!==baseURL){errors.push('external');return route.abort()}
    return route.continue()
  })
  cli(['pair'],cli(['issue'])+'\n')
  await page.emulateMedia({reducedMotion:'reduce'})
  await pair(page)
  await createPerson(page,'青桐',true)
  await createPerson(page,'观澜')
  const chief=button(page,'查看青桐的身份')
  await chief.press('Enter')
  const info=page.getByRole('complementary')
  await expect(info).toContainText('总协调者')
  await info.getByRole('button',{name:'编辑身份'}).click()
  await page.getByRole('dialog').getByLabel('显示名称').fill('    ')
  await button(page,'保存身份').click()
  await expect(page.getByRole('dialog').getByRole('alert')).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(info.getByText('青桐',{exact:true})).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(chief).toBeFocused()
  await nav(page,'Space').click()
  await button(page,'新建空间').click()
  await page.locator('dialog input[name=name]').fill('科研')
  await page.locator('dialog button[type=submit]').click()
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await page.getByRole('button',{name:/^科研/}).first().click()
  await expect(button(page,'交给空间负责人')).toBeDisabled()
  await button(page,'指定接收人').click()
  const dlg=page.getByRole('dialog')
  await dlg.locator('select').selectOption({index:2})
  await button(page,'保存接收人').click()
  await expect(button(page,'交给空间负责人')).toBeEnabled()
  await expect(info).toContainText('观澜')
  await page.keyboard.press('Escape')
  await nav(page,'Agents').click()
  await button(page,'查看观澜的身份').click()
  await expect(info).toContainText('观澜')
  await page.keyboard.press('Escape')
  await nav(page,'首页').click()
  for(const width of [1440,1280,820,720,390]){
    await page.setViewportSize({width,height:900})
    expect(await page.evaluate(()=>document.body.scrollWidth<=innerWidth)).toBeTruthy()
    if(root)await page.screenshot({path:join(root,'m4-home-'+width+'.png'),animations:'disabled'})
  }
  await page.reload()
  await expect(chief).toBeVisible()
  expect(read('projects')).toEqual([])
  expect(read('agents')).toEqual([])
  const people=read('identities')
  expect(people).toHaveLength(2)
  expect(people.filter(r=>r.data.coordinator)).toHaveLength(1)
  expect(read('spaces')[0].data.contact_id).toBe(people.find(a=>a.data.name==='观澜')!.id)
  // Start with zero projects. Then use the existing, isolated two-project fixture.
  execFileSync(process.env.CLOSURE_PYTHON!,['tests/m3_fixture.py'])
  await page.setViewportSize({width:1280,height:900})
  await button(page,'刷新视图').click()
  await nav(page,'Agents').click()
  await chief.click()
  for(let i=1;i<=2;i++){
    await button(page,'绑定执行身份').click()
    await button(page,'确认绑定').click()
    await expect(info.locator('.membership')).toHaveCount(i)
    await expect(info.getByText('可引用 1 个项目知识版本')).toHaveCount(i)
  }
  await info.getByRole('button',{name:'撤销参与'}).first().click()
  await button(page,'确认撤销参与').click()
  await expect(info.getByText('可引用 1 个项目知识版本')).toHaveCount(1)
  await expect(info.getByText('已撤销',{exact:true})).toHaveCount(1)
  expect(read('participations').map(x=>x.data.state).sort()).toEqual(['active','revoked'])
  if(root)await page.screenshot({path:join(root,'m4-participation.png'),animations:'disabled'})
  expect(errors).toEqual([])
  if(root)writeFileSync(join(root,'t25-ui.json'),JSON.stringify({status:'passed',errors,profiles:people.length,initialProjects:0,activeAfterRevocation:1,revoked:1}))
})
