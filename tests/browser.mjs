// A separate browser session for the CLI/PG restart acceptance test.
import {chromium} from '../web/node_modules/playwright/index.mjs'
import {createInterface} from 'node:readline'
const browser=await chromium.launch({channel:'chrome',headless:true})
const page=await browser.newPage({viewport:{width:1440,height:960}})
page.setDefaultTimeout(12000)
let cursor=0, version=0
page.on('response',async r=>{
  const path=new URL(r.url()).pathname
  if (r.ok() && (path.endsWith('/snapshot')||path.endsWith('/commands'))) {
    try {
      const value=await r.json()
      cursor=Math.max(cursor,value.as_of_cursor??value.cursor??0)
      const control=value.resources?.find(row=>row.kind==='system')??(value.resource?.kind==='system'?value.resource:null)
      if(control)version=Math.max(version,control.version)
    } catch {}
  }
})
try {
// readline starts consuming stdin immediately. Attach the iterator synchronously
// so a command queued during Chrome startup cannot be emitted without a listener.
const input=createInterface({input:process.stdin})
for await(const line of input){
  const {action,origin,token,settled,progress,reserved,path}=JSON.parse(line)
  if(action==='close')break
  if(action==='ready'){console.log(JSON.stringify({action}));continue}
  try{
    if(action==='pair'){
      await page.goto(origin)
      await page.locator('input[name=token]').fill(token)
      await page.getByRole('button',{name:'连接工作台'}).click()
      await page.getByText('工作概览',{exact:true}).waitFor()
    }else{
      await page.reload({waitUntil:'domcontentloaded'})
      await page.getByText('已同步',{exact:true}).first().waitFor()
    }
    if(action==='pause'||action==='resume'){
      const label=action==='pause'?'全局暂停':'恢复调度'
      await page.getByRole('button',{name:label,exact:true}).click()
      await page.getByRole('button',{name:'确认'+label,exact:true}).click()
      await page.getByRole('button',{name:action==='pause'?'恢复调度':'全局暂停',exact:true}).waitFor()
    }
    if(settled!==undefined){
      const a=page.locator('.account').filter({hasText:/\/ 10 calls/}).first()
      await a.locator('.amount b').getByText(String(settled),{exact:true}).or(a.locator('.amount b').filter({hasText:new RegExp('^'+settled+'$')})).first().waitFor()
      await a.getByText('预留 '+reserved,{exact:true}).waitFor()
      await a.getByText('未结 0',{exact:true}).waitFor()
      await page.locator('.fraction b').filter({hasText:new RegExp('^'+progress+'$')}).first().waitFor()
      if(path)await page.screenshot({path})
    }
    const paused=await page.locator('.notice.warning').filter({hasText:'全局已暂停'}).count()>0
    console.log(JSON.stringify({action,cursor,version,paused,settled,progress,reserved}))
  }catch(e){console.log(JSON.stringify({error:e.name,action,text:(await page.locator('body').innerText()).slice(0,550)}))}
}
}finally{await browser.close()}
