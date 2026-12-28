import {test} from '@playwright/test'
import {fresh} from './desk'
import {record} from './plan-flow'
import {conversationProjects} from './conversation-project-flow'

test('T30 • clarify, revise, approve and append tasks inside the same CEO chat',async({page,baseURL})=>{
  test.skip(!fresh,'Requires isolated controller')
  record('t30-conversation',{...await conversationProjects(page,baseURL),transport:'mock'})
})
