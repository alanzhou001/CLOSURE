import {test} from '@playwright/test'
import {join} from 'node:path'
import {mkdirSync} from 'node:fs'
import {cli,fresh,pair} from './desk'
import {root} from './plan-flow'
import {portfolioFlow} from './portfolio-flow'

test('T48 • two approvals, decline, reorder and sign off two different projects',async({page,browser,baseURL})=>{
  test.skip(!fresh,'Isolated fixture required')
  test.setTimeout(300000)
  if(root)mkdirSync(root,{recursive:true})
  cli(['pair'],cli(['issue'])+'\n')
  await pair(page)
  const c=await browser.newContext({baseURL,storageState:await page.context().storageState(),viewport:{width:1440,height:960},
    ...(root&&process.env.PLAYWRIGHT_BROWSERS_PATH?{recordVideo:{dir:join(root,'video-buffer'),size:{width:1440,height:960}}}:{})})
  const p=await c.newPage()
  try{
    await portfolioFlow(p)
  }finally{
    const v=p.video()
    if(root&&!await p.locator('input[name=token],input[type=password]').count())await p.screenshot({path:join(root,'t48-last.png')})
    await c.close()
    if(v&&root){await v.saveAs(join(root,'t48-continuous.webm'));await v.delete()}
  }
})
