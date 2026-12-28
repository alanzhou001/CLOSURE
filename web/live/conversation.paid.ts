import {test} from '@playwright/test'
import {conversationProjects} from '../tests/conversation-project-flow'
import {record} from '../tests/plan-flow'

test('T30 • one CEO conversation from clarification to append receipt',async({page,baseURL})=>{
  const proof=await conversationProjects(page,baseURL,true)
  record('browser',{...proof,transport:process.env.CLOSURE_PUBLIC_RUN==='conversation-offline'?'mock':'deepseek'})
})
