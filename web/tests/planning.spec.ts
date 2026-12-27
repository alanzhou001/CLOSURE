
import {test} from '@playwright/test'
import {fresh} from './desk'
import {planFlow,record} from './plan-flow'

test('T29 • responsible contact, clarification, owner edits, cost and revision history',async({page,baseURL})=>{
  test.skip(!fresh,'Requires isolated controller')
  record('t29',await planFlow(page,baseURL))
})
