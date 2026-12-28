import {test,expect} from '@playwright/test'
import {fresh} from './desk'
import {teamFlow} from './team-flow'
import {record} from './plan-flow'

test('T33 • manual judgment precedes final acceptance with a larger local input',async({page,baseURL})=>{
  test.skip(!fresh,'Requires an isolated workbench')
  const csv='id,cohort,old,new,unit\na,A,1,2,kg\n'+'b,A,12,22,g\n'.repeat(250)+'c,B,,0,g\nd,B,10,30,g\n'
  expect(csv.length).toBeGreaterThan(2048)
  const result=await teamFlow(page,baseURL,{route:'manual',csv,human:true,
    reference:[['A','2','0','1010','g'],['B','1','1','20','g']]})
  expect(result.checkpoint.assessed).toBeLessThan(result.checkpoint.accepted)
  record('t33-human',result)
})
