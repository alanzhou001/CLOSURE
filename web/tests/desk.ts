import { mkdirSync, writeFileSync } from 'node:fs'
import { isAbsolute, join } from 'node:path'
import { expect, type Page } from '@playwright/test'
import { execFileSync } from 'node:child_process'
import type { Resource, View } from '../src/contract.generated'

export const fresh = process.env.CLOSURE_E2E === '1'
export function cli(args:string[], input?:string) {
  const result=execFileSync(process.env.CLOSURE_PYTHON || '../.venv/bin/python', ['-m','closure',...args],
    { input, encoding:'utf8', stdio:['pipe','pipe','pipe'], timeout:60000 })
  return result.trim()
}
export function read<K extends Resource['kind']>(kind:K): View<K>[] {
  return JSON.parse(cli(['inspect',kind]))
}
export const button=(page:Page,name:string)=>page.getByRole('button',{name,exact:true})
export const nav=(page:Page,name:string)=>page.getByRole('navigation').getByRole('button',{name,exact:true})
export async function pair(page:Page,token?:string) {
  await page.goto('/',{waitUntil:'domcontentloaded'})
  const key=page.locator('input[name=token]')
  await expect(key).toBeVisible()
  await key.fill(token??cli(['issue']))
  await button(page,'连接工作台').click()
  await expect(page.getByText('工作概览',{exact:true})).toBeVisible()
  await expect(page.locator('.bar .status')).toHaveText('已同步')
  expect(await page.evaluate(()=>[sessionStorage.length,localStorage.length])).toEqual([0,0])
}

export function evidence(page:Page,suite:'workspace'|'transport'|'identity'|'revision'|'approvals'){
  const root=process.env.CLOSURE_EVIDENCE
  if(root&&(!isAbsolute(root)||!fresh))throw Error('Evidence requires an absolute directory and isolated instance')
  const images:string[]=[]
  if(root)mkdirSync(root,{recursive:true})
  return {
    async capture(view:string) {
      if(!root)return
      await expect(page.locator('input[type=password],input[name=token]')).toHaveCount(0)
      const name='t14-'+view+'.png'
      await page.screenshot({path:join(root,name),animations:'disabled'})
      images.push(name)
    },
    finish(observations:Record<string,unknown>){
      const result={suite,contract:'1.4.0',status:'passed',images,...observations}
      if(root)writeFileSync(join(root,'t14-'+suite+'.json'),JSON.stringify(result,null,2)+'\n')
      console.log('T14 '+JSON.stringify(result))
    },
  }
}
