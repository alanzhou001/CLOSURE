import {test} from '@playwright/test'
import {readFileSync} from 'node:fs'
import {join} from 'node:path'
import {teamFlow} from '../tests/team-flow'
import {record} from '../tests/plan-flow'

test('T33 • single continuous owner session from empty database to accepted delivery',async({page,baseURL})=>{
  const path=process.env.CLOSURE_EVIDENCE!
  const {sample,route,single,redo,revoke}=JSON.parse(readFileSync(join(path,'trial.json'),'utf8'))
  try{
    const proof=await teamFlow(page,baseURL,{route,live:true,csv:sample.csv,reference:sample.reference,single,redo,revoke})
    const video=page.video()
    if(!video)throw Error('Continuous recording required')
    await page.close()
    await video.saveAs(join(path,'continuous.webm'))
    record('t33',{...proof,transport:process.env.CLOSURE_PUBLIC_RUN})
  }catch(error){
    if(!page.isClosed()&&!await page.locator('input[name=token],input[type=password]').count())
      await page.screenshot({path:join(path,'interruption.png')})
    throw error
  }
})
