import {test} from 'node:test'
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import ts from 'typescript'

// The classifier is pure. Exercise the production TypeScript on all supported Node versions.
const source = readFileSync(new URL('../src/retirement.ts', import.meta.url), 'utf8')
const {outputText} = ts.transpileModule(source, {
  compilerOptions: {target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext}
})
const {retiredWorker} = await import('data:text/javascript;base64,'+Buffer.from(outputText).toString('base64'))

test('T33 T36 only kernel retirement of this terminal team keeps the owner receipt open', () => {
  const event = {
    type:'worker.changed', actor:{kind:'kernel'}, subject:{id:'worker1',kind:'worker'},
    payload:{state:'revoked',reason:'TEAM_RETIRED',refs:[
      {kind:'application',id:'app1',version:7}, {kind:'team',id:'team1',version:3}
    ]}
  }
  const view = [
    {kind:'applications',id:'app1',version:7,data:{team_id:'team1',project_id:'project1',delivery_state:'accepted'}},
    {kind:'workers',id:'worker1',data:{project_ids:['project1'],trust_class:'business'}}
  ]
  assert.equal(retiredWorker(event,view),true)
  view[0].data.delivery_state='stopped'
  assert.equal(retiredWorker(event,view),true)
  for(const change of [
    (e)=>e.type='grant.changed', (e)=>e.actor.kind='owner', (e)=>e.subject.kind='grant',
    (e)=>e.subject.id='other', (e)=>e.payload.reason=null, (e)=>e.payload.refs=[],
    (e)=>e.payload.refs.reverse(), (e)=>e.payload.refs[1].id='other', (e)=>e.payload.refs[0].version++,
    (e,v)=>v[0].data.delivery_state='submitted', (e,v)=>v[0].data.delivery_state='stale',
    (e,v)=>v[1].data.project_ids=['other'], (e,v)=>v[1].data.project_ids.push('more'),
    (e,v)=>v[1].data.trust_class='gateway', (e,v)=>v.pop(), (e,v)=>v.shift()
  ]){
    const [e,v]=structuredClone([event,view])
    change(e,v)
    assert.equal(retiredWorker(e,v),false,change.toString())
  }
})
