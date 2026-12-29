import {test} from '@playwright/test'
import {join} from 'node:path'
import {cli,pair} from '../tests/desk'
import {portfolioFlow} from '../tests/portfolio-flow'

test('T46 T48 • uninterrupted cross-project authorization, queue, recommendation and acceptance',async({browser,page,baseURL})=>{
  const root=process.env.CLOSURE_EVIDENCE!
  cli(['pair'],cli(['issue'])+'\n')
  await pair(page)
  const size={width:1440,height:960}
  const c=await browser.newContext({baseURL,storageState:await page.context().storageState(),viewport:size,
    recordVideo:{dir:join(root,'buffer'),size}})
  const p=await c.newPage()
  try{
    await portfolioFlow(p,process.env.CLOSURE_PUBLIC_RUN==='m6-guarded',true)
  }finally{
    const v=p.video()!
    if(!await p.locator('input[name=token],input[type=password]').count())await p.screenshot({path:join(root,'last.png')})
    await c.close()
    await v.saveAs(join(root,'continuous.webm'))
    await v.delete()
  }
})
