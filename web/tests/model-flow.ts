
import {expect,type Page} from '@playwright/test'
import {button} from './desk'
import {card,verifyLink} from './chat-flow'

export async function addKey(page:Page,vendor='deepseek'){
  await button(page,'添加 API 密钥').click()
  const dlg=page.getByRole('dialog')
  await dlg.getByLabel('服务商').selectOption(vendor)
  await button(page,'打开安全输入框').click()
  await expect(dlg).toHaveCount(0)
  await expect(page.locator('.credential-list')).toContainText(vendor==='deepseek'?'DeepSeek':'OpenAI')
}

export async function allow(page:Page,calls:number,funds:string){
  const dlg=page.getByRole('dialog')
  await button(page,'设置调用额度').click()
  await dlg.locator('[name=calls]').fill(String(calls))
  await dlg.locator('[name=funds]').fill(funds)
  await dlg.getByRole('checkbox').check()
  await button(page,'确认额度并启用').click()
  await expect(dlg).toHaveCount(0)
  await expect(button(page,'调整总额度')).toBeVisible()
}

export async function connect(page:Page,alias:string,count:number,money:string,model='deepseek-flash'){
  const dlg=page.getByRole('dialog')
  await button(page,'新建连接').click()
  await dlg.getByLabel('连接名称').fill(alias)
  await dlg.locator('[name=model]').selectOption(model)
  await dlg.locator('[name=calls]').fill(String(count))
  await dlg.locator('[name=funds]').fill(money)
  await button(page,'保存连接').click()
  await expect(dlg).toHaveCount(0)
  await expect(card(page,alias)).toContainText('待探测')
  await verifyLink(page,alias)
}

export async function assign(page:Page,name:string,primary:string,backup?:string){
  await button(page,'配置'+name+'的模型').click()
  const dlg=page.getByRole('dialog')
  await dlg.locator('[name=primary]').selectOption({label:primary})
  if(backup)await dlg.locator('[name=backup]').selectOption({label:backup})
  await button(page,'保存路由').click()
  await expect(dlg).toHaveCount(0)
  await expect(page.locator('.identity-route').filter({hasText:name})).toContainText(primary)
}
