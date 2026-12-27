import {test} from '@playwright/test'
import {planFlow,record} from '../tests/plan-flow'

test('T29 • synthetic clarification and review with three responsible contacts',async({page,baseURL})=>{
  const proof=await planFlow(page,baseURL,true)
  record('browser',{...proof,transport:process.env.CLOSURE_PUBLIC_RUN==='planning-offline'?'mock':'deepseek'})
})
