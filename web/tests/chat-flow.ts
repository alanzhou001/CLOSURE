import {expect,type Page} from '@playwright/test'
import {button,nav,pair,cli} from './desk'

export async function prepare(page:Page, baseURL:string|undefined, bootstrap=true){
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
    await dlg.getByLabel('职责').fill('解答问题')
    if(chief)await dlg.getByLabel('总协调者').check()
    await button(page,'保存身份').click()
    await expect(dlg).toHaveCount(0)
  }
  await nav(page,'设置').click()
  await expect(button(page,'新建连接')).toBeEnabled()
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
