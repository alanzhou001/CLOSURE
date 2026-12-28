import {test} from '@playwright/test'
import {fresh} from './desk'
import {teamFlow,type Trial} from './team-flow'
import {record} from './plan-flow'

const route=(process.env.CLOSURE_TEAM_ENTRY||'coordinator') as Trial['route']
test('T33 • separate team approval and delivery acceptance via '+route,async({page,baseURL})=>{
  test.skip(!fresh,'Requires an isolated workbench')
  const csv='id,cohort,old,new,unit\na,A,1,2,kg\nb,A,12,22,g\nb,A,12,22,g\nc,B,,0,g\nd,B,99,20,g\nd,B,10,30,g\n'
  record('t33-'+route,await teamFlow(page,baseURL,{route,csv,
    reference:[['A','2','0','1010','g'],['B','1','1','20','g']],redo:route==='coordinator',revoke:route==='manual'}))
})
