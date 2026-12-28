import {test} from '@playwright/test'
import {fresh} from './desk'
import {teamFlow} from './team-flow'
import {record} from './plan-flow'

test('T33 T38 • a bad row assessment spends the shared retry, never owner acceptance',async({page,baseURL})=>{
  test.skip(!fresh,'Requires an isolated workbench')
  const csv='id,cohort,old,new,unit\na,A,1,2,kg\nb,A,12,22,g\nc,B,,0,g\nd,B,10,30,g\n'
  record('t33-retry',await teamFlow(page,baseURL,{route:'manual',csv,wrongRows:true,
    reference:[['A','2','0','1010','g'],['B','1','1','20','g']]}))
})
