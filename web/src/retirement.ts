import type {Event, Resource} from './contract.generated'

/** Classify a kernel retirement, never a user command or an unrecognized revocation. */
export function retiredWorker(event:Event, resources:readonly Resource[]){
  const {payload, subject, actor}=event
  if(event.type!=='worker.changed'||actor.kind!=='kernel'||subject.kind!=='worker'||
    payload.state!=='revoked'||payload.reason!=='TEAM_RETIRED'||payload.refs.length!==2)return false
  const [app,team]=payload.refs
  if(app.kind!=='application'||team.kind!=='team')return false
  const receipt=resources.find(r=>r.kind==='applications'&&r.id===app.id)
  if(receipt?.kind!=='applications'||receipt.version!==app.version||receipt.data.team_id!==team.id||
    !['accepted','stopped'].includes(receipt.data.delivery_state??''))return false
  return resources.some(r=>r.kind==='workers'&&r.id===subject.id&&r.data.trust_class==='business'&&
    r.data.project_ids.length===1&&r.data.project_ids[0]===receipt.data.project_id)
}
