"""Executable contract examples for CLOSURE. No server, database or external actions."""
from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker

TYPES = dict(delegate_lease='RunLease',delegate='Command',delegated='GraphView',continuation='Resource',
             probe='Capabilities', mission='Command', plan='PlanningSnapshot', proposal='PlanProposal',
             graph='Command', project_graph='GraphView', after_A='Resource',
             spec='AgentSpec', manifest='SnapshotManifest', context='ContextBundle',
             decision='Decision', claim='ClaimResult', lease='RunLease',
             finish='Finish', request='ReviewRequest', submit='Command',
             work='RunLease', effect='Effect', approval='ApprovalObject',
             resolve='Command', dispatch='RunLease', attempt='AttemptView',
             reconcile='Command', resume='RunLease')
MACHINES = dict(approval_confirmed='TaskState', review_reassigned='TaskState',
                delegation='TaskState', dispatch_confirmed='RunState',
                dispatch_lost='RunState', retry_after_review='TaskState',
                effect_confirmed='AttemptState', approval_consumed='ApprovalState',
                abandoned_review='ReviewState')
REVIEW_FIELDS = ('task_id','target_run_id','graph_revision','snapshot_id','criteria_version',
                 'policy_version','input_manifest_hash','required_checks','evidence')


def expect(value, invariant):
    if not value:
        raise ValueError(invariant)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def digest(value):
    # Sufficient for these fixtures only. No floats, non-ASCII keys, or large integers.
    def guard(v):
        if isinstance(v, dict):
            expect(all(k.isascii() for k in v), 'fixture-key')
            for child in v.values():
                guard(child)
        if isinstance(v, list):
            for child in v:
                guard(child)
        expect(not isinstance(v,float) and (not isinstance(v,int) or abs(v)<2**53), 'fixture-number')
    guard(value)
    return sha(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',',':')).encode())


def subset(d, *fields):
    return {k:d[k] for k in fields}


def ref(d):
    return subset(d,'kind','id','version')


def current_keys(keys, obligations, targets, valid_proofs):
    """Reference rule only. Caller has already selected the current revisions and proofs."""
    covered=set()
    for key in keys:
        responsible={project:status for (k,project),status in obligations.items()
                     if k==key and status!='released'}
        if responsible and all(status=='mapped' and targets.get((key,project))
                               and all((key,project,task) in valid_proofs
                                       for task in targets[key,project])
                               for project,status in responsible.items()):
            covered.add(key)
    return covered


def check_projects():
    x,y=('k','P1'),('k','P2')
    targets={x:['A'],y:['B','C']}
    one={(*x,'A')}
    both=one|{(*y,'B'),(*y,'C')}
    trials=[
        ('mapped','pending',one,False),
        ('mapped','mapped',one|{(*y,'B')},False),
        ('mapped','mapped',both,True),
        ('released','released',both,False),
        ('mapped','released',one,True)]
    for left,right,proofs,expected in trials:
        expect(bool(current_keys({'k'},{x:left,y:right},targets,proofs))==expected,'multi-project')
    return len(trials)


def verify(f, raw, edges):
    r, ids = f['records'], f['id_map']
    p, cmd, view = r['plan'], r['graph'], r['project_graph']
    g, lease, m = cmd['payload'], r['lease'], r['manifest']
    task = g['add_tasks'][0]
    expect(r['mission']['type']=='mission.create' and r['mission']['payload']['acceptance']==p['acceptance']
           and p['goal']==r['mission']['payload']['objective'], 'mission')
    expect(cmd['type']=='graph.revise' and g==r['proposal']['graph'] and
           p['version']==cmd['expected_version'] and g['base_revision']==p['graph_revision']==0
           and p['criteria_version']==g['criteria_version']==view['criteria_version']
           and view['revision']==1 and p['project_id']==g['project_id']==view['project_id'], 'graph-cas')
    expect(len(set(ids.values()))==len(ids)==len(g['add_tasks']) and
           view['nodes']==[ids[t['client_ref']] for t in g['add_tasks']] and
           view['edges']==[dict(from_task_id=ids[e['from']['client_ref']],
                                to_task_id=ids[e['to']['client_ref']]) for e in g['add_edges']]
           and view['edges']==[dict(from_task_id=ids['A'],to_task_id=ids['B'])], 'graph-edges')
    expect(view['mappings']==[dict(criterion_key=b['criterion_key'],
           targets=[dict(task_id=ids[t['client_ref']]) for t in b['targets']]) for b in g['mappings']], 'mapping')
    a = r['after_A']['data']
    obligations={(b['criterion_key'],b['project_id']):b['status'] for b in a['obligations']}
    keys={b['key'] for b in p['acceptance']}
    expect(a['acceptance']==p['acceptance'] and len(obligations)==len(a['obligations']) and
           obligations=={(k,p['project_id']):'mapped' for k in keys}, 'responsibility')
    targets={(b['criterion_key'],p['project_id']):[t['task_id'] for t in b['targets']] for b in view['mappings']}
    accepted=current_keys(keys,obligations,targets,{('calculation',p['project_id'],ids['A'])})
    expect(a['accepted_keys']==sorted(accepted)==['calculation'] and a['complete']==(accepted==keys)
           and not a['unmapped_keys'], 'current-progress')
    ctx, d, b = r['context'], r['decision'], lease['binding']
    chosen=d['chosen']
    expect(chosen in d['candidates'] and not chosen['exclusion_reasons'] and
           chosen['estimate']==d['estimate']==b['cost_caps'] and
           chosen['agent_id']==task['assigned_agent_id']==lease['agent_id'] and
           r['spec']==b['spec'] and chosen['runtime_id']==lease['runtime_id']==r['spec']['runtime_id']
           and chosen['spec_id']==lease['spec_id']==m['spec_id'] and chosen['model_id']==lease['model_id']
           and chosen['required_tool_ids']==task['required_tool_ids']==lease['required_tool_ids'], 'binding')
    probe=r['probe']
    expect(probe['available'] and probe['revision']==b['runtime_revision']
           and probe['runtime_id']==lease['runtime_id'] and 'calls' in probe['usage_units'], 'runtime-version')
    wait = min(chosen['eligible_wait_seconds'],12000)
    expect(chosen['priority']==task['priority'] and chosen['wait_bonus']==wait/600 and
           task['deadline'] is None and chosen['deadline_bonus']==0 and
           chosen['score600']==task['priority']*600+wait==chosen['score']*600, 'score')
    expect(lease['project_id']==m['project_id']==ctx['project_id']==p['project_id'] and
           chosen['snapshot_id']==lease['snapshot_id']==ctx['snapshot_id'] and
           view['revision']==d['graph_revision']==m['graph_revision']==lease['graph_revision']==ctx['graph_revision']
           and m['criteria_version']==view['criteria_version']==lease['criteria_version']
           and m['policy_version']==d['policy_version']==lease['policy_version']
           and m['knowledge_epoch']==p['knowledge_epoch'] and not m['stale'], 'input-version')
    refs=m['refs']
    expect(refs==ctx['refs']==lease['required_inputs']==task['required_inputs'] and
           refs==[ref(v) for v in m['input_evidence']]==[v['ref'] for v in m['bindings']] and
           [v['kind'] for v in m['bindings']]==['artifact','head'] and
           m['input_evidence']==ctx['input_evidence'] and
           [v['sha256'] for v in m['input_evidence']]==[sha(raw),sha(f['source_body'].encode())], 'material')
    expect(digest({k:v for k,v in m.items() if k not in ('manifest_hash','stale')})
           ==m['manifest_hash']==b['input_manifest_hash']==ctx['input_manifest_hash'], 'input-digest')
    claim, end = r['claim']['lease'],r['finish']
    expect(subset(claim,'run_id','fence','lease_until')==subset(lease,'run_id','fence','lease_until')
           and subset(end,'run_id','fence')==subset(lease,'run_id','fence')
           and lease['task_id']==chosen['task_id']==d['task_id']==ids['A'], 'fence')
    req, sub = r['request'], r['submit']['payload']
    fields=('task_id','review_id','target_run_id','snapshot_id','criteria_version','manifest_hash')
    expect(r['submit']['type']=='review.submit' and r['submit']['expected_version']==req['version']
           and subset(req,*fields)==subset(sub,*fields) and req['target_run_id']==lease['run_id']
           and req['input_manifest_hash']==m['manifest_hash'] and req['task_id']==ids['A']
           and req['snapshot_id']==lease['snapshot_id'] and req['criteria_version']==m['criteria_version']
           and req['graph_revision']==view['revision'] and req['policy_version']==lease['policy_version'], 'review-target')
    expect(req['reviewer_id']!=lease['agent_id'], 'self-review')
    expect(end['result']['status']=='succeeded' and end['result']['output_refs']==[ref(req['evidence'][0])]
           and req['evidence'][1:]==m['input_evidence']
           and req['evidence'][0]['sha256']==sha(f['output_utf8'].encode()), 'output')
    expect(req['criteria']==[check['text'] for check in req['required_checks']]
           and req['required_checks']==[dict(key='local.1',text=task['criteria'][0]),p['acceptance'][0]]
           and req['manifest_hash']==digest(subset(req,*REVIEW_FIELDS)), 'review-digest')
    expect(sub['verdict']=='pass' and sorted(c['key'] for c in sub['checks'])==
           sorted(c['key'] for c in req['required_checks']) and
           all(c['evidence']==req['evidence'] for c in sub['checks']) and
           sub['evidence']==req['evidence'], 'coverage')
    # Alternative branch from the same starting graph. These branches do not share a live run.
    parent,command,next_graph,link=r['delegate_lease'],r['delegate'],r['delegated'],r['continuation']['data']
    payload=command['payload']
    child,successor=payload['child_spec'],payload['resume_spec']
    expect(command['type']=='task.delegate' and parent['task_version']==command['expected_version']
           and parent['graph']==view and parent['graph_revision']==payload['base_revision']
           and parent['criteria_version']==payload['criteria_version']==next_graph['criteria_version']
           and link['parent_run_id']==parent['run_id']
           and link['parent_task_id']==parent['task_id']==payload['parent_task_id']==ids['A'], 'delegate-version')
    expect(child['assigned_agent_id']==payload['assignment'] and child['client_ref']!=successor['client_ref']
           and successor==dict(task,supersedes_id=ids['A'],client_ref=successor['client_ref']), 'delegate-contract')
    c,after=link['child_task_id'],link['resume_task_id']
    expect(next_graph['project_id']==p['project_id'] and next_graph['revision']==view['revision']+1
           and next_graph['nodes']==[c,after,ids['B']] and next_graph['edges']==[
               dict(from_task_id=c,to_task_id=after),dict(from_task_id=after,to_task_id=ids['B'])]
           and next_graph['mappings']==[dict(criterion_key='calculation',targets=[dict(task_id=after)]),
                                         view['mappings'][1]], 'delegate-edges')
    # Separate, single-intent simulated action with a lost receipt followed by reconciliation.
    w, x, y = r['work'],r['dispatch'],r['resume']
    eff, appr, choice = r['effect'],r['approval'],r['resolve']['payload']
    attempt, case = r['attempt'],r['reconcile']['payload']
    line=case['items'][0]
    expect([q['segment_kind'] for q in (w,x,y)]==['work','dispatch','resume']
           and len({q['run_id'] for q in (w,x,y)})==3 and x['recovery_point_id']!=y['recovery_point_id']
           and all(len({q[k] for q in (w,x,y)})==1 for k in ['task_id','execution_round_id','project_id'])
           and w['limits']['max_resume_segments']>=2 and w['limits']==y['limits'], 'segments')
    expect(x['worker_id'] in f['workers']['gateway'] and w['worker_id'] in f['workers']['business']
           and y['worker_id'] in f['workers']['business']
           and not set(f['workers']['business']).intersection(f['workers']['gateway']), 'gateway')
    expect(eff['action']==appr['action'] and eff['run_id']==w['run_id'] and eff['fence']==w['fence']
           and appr['input_manifest']==w['binding']['input_manifest_hash']==x['binding']['input_manifest_hash']
           and appr['budget_cap']==x['binding']['cost_caps'] and
           subset(eff['action'],'tool_id','tool_revision')==subset(x['binding']['tool_bindings'][0],'tool_id','tool_revision')
           and choice['action_digest']==digest(appr) and choice['verdict']=='approved', 'approval-binding')
    expect(appr['intent_id']==x['dispatch_intent_id']==attempt['intent_id']==line['intent_id']
           ==x['actions'][0]['intent_id']==y['actions'][0]['intent_id']
           and x['actions'][0]['state']=='approved' and choice['approval_id']==attempt['approval_id']
           ==x['actions'][0]['approval_id'] and eff['slot']==x['actions'][0]['slot']==y['actions'][0]['slot'], 'intent')
    expect(x['run_id']==attempt['run_id']==case['run_id'] and attempt['state']=='unknown' and
           attempt['id']==line['attempt_id'] and attempt['version']==line['expected_version'] and
           line['outcome']=='effect_confirmed' and not case['request_reapproval'] and
           y['actions'][0]['state']=='confirmed' and y['actions'][0]['receipt']==line['evidence'][0], 'reconcile')
    expect(set(f['traces'])==MACHINES.keys(), 'trace-set')
    for name,machine in MACHINES.items():
        path=f['traces'][name]
        expect(len(path)>1 and all(dst in edges[machine][src] for src,dst in zip(path,path[1:])), 'state-edge')


def check_old_shapes(root,schema,baseline=None):
    probes=json.loads((root/'examples/v11-probes.json').read_text(encoding='utf8'))
    required={'TaskSpec','RunResult','ReviewSubmit','RunLease','TaskDelegate','MissionCreate',
              'ApprovalObject','SimulatedAction','AttemptView','RunView','ReviewRequest'}
    expect({probe['definition'] for probe in probes}==required and len(probes)==11,'old-shapes')
    schemas=[(schema,False)]
    if baseline:
        from io import BytesIO
        from zipfile import ZipFile
        data=Path(baseline).read_bytes()
        expect(sha(data)=='cd31dad49a705014081336cb3ca60fdaeae37ed55987df6840a87ab88dcd673b',
               'expected original CLOSURE v1.1 archive')
        with ZipFile(BytesIO(data)) as package:
            schemas.append((json.loads(package.read('contracts/domain.schema.json')),True))
    for doc,expected in schemas:
        for probe in probes:
            kind=probe['definition']
            validator=Draft202012Validator({**doc,'$ref':'#/$defs/'+kind},format_checker=FormatChecker())
            expect(validator.is_valid(probe['data'])==expected, 'unexpected compatibility '+kind)
    return 'v1.1.1 rejected=11'+(' v1.1 accepted=11' if baseline else '')


def check_handoffs(root,baseline=None):
    def load(file):
        return json.loads((root/file).read_text(encoding='utf8'))
    f=load('examples/handoffs.json')
    edges=load('contracts/states.json')['transitions']
    schema=load('contracts/domain.schema.json')
    api=load('contracts/openapi.json')['paths']
    records=f['records']
    expect(records.keys()==TYPES.keys(),'record-set')
    validators={k:Draft202012Validator({**schema,'$ref':'#/$defs/'+k},format_checker=FormatChecker())
                for k in set(TYPES.values())}
    for name,typ in TYPES.items():
        errors=list(validators[typ].iter_errors(records[name]))
        expect(not errors, f'{name}: {str(errors[:1])[:360]}')
    for path,role in [('/worker/targets/{target_kind}/{id}','runToken'),
                      ('/reviews/{review_id}/evidence/{id}','ownerSession')]:
        allowed = [{role:[]}] + ([{'m4OwnerSession':[]}] if role=='ownerSession' else [])
        expect(api[path]['get']['security']==allowed, 'reader-identity')
    raw=(root/'examples/m1-reproduction/v1.csv').read_bytes()
    verify(f,raw,edges)
    # Every negative mutates an otherwise structurally valid record. The semantic check
    # must reject the specific mismatch, not an unrelated shape error.
    changes=[
        ('graph.expected_version',3,'graph-cas'),
        ('project_graph.edges.0.to_task_id',f['id_map']['A'],'graph-edges'),
        ('after_A.data.obligations.0.status','pending','responsibility'),
        ('after_A.data.complete',True,'current-progress'),
        ('lease.binding.runtime_revision',2,'runtime-version'),
        ('lease.binding.cost_caps.0.amount',2,'binding'),
        ('decision.chosen.score600',1,'binding'),
        ('context.graph_revision',2,'input-version'),
        ('context.input_evidence.0.sha256','0'*64,'material'),
        ('lease.binding.input_manifest_hash','0'*64,'input-digest'),
        ('finish.fence',2,'fence'),
        ('submit.payload.target_run_id',f['id_map']['B'],'review-target'),
        ('request.reviewer_id',records['lease']['agent_id'],'self-review'),
        ('request.evidence.0.sha256','0'*64,'output'),
        ('request.required_checks.0.text','替换规则','review-digest'),
        ('submit.payload.checks',records['submit']['payload']['checks'][:1],'coverage'),
        ('submit.payload.checks.0.key','calculation','coverage'),
        ('delegate.expected_version',1,'delegate-version'),
        ('delegate.payload.assignment',f['id_map']['B'],'delegate-contract'),
        ('delegate.payload.resume_spec.max_attempts',3,'delegate-contract'),
        ('delegated.mappings.0.targets.0.task_id',f['id_map']['A'],'delegate-edges'),
        ('resume.recovery_point_id',records['dispatch']['recovery_point_id'],'segments'),
        ('dispatch.worker_id',records['work']['worker_id'],'gateway'),
        ('effect.action.params.artifact_version.sha256','0'*64,'approval-binding'),
        ('resolve.payload.action_digest','0'*64,'approval-binding'),
        ('attempt.intent_id',f['id_map']['A'],'intent'),
        ('reconcile.payload.items.0.expected_version',3,'reconcile'),
        ('reconcile.payload.request_reapproval',[records['attempt']['id']],'reconcile'),
        ('resume.actions.0.state','unknown','reconcile')]
    for path,value,reason in changes:
        trial=deepcopy(f)
        parts=path.split('.')
        cur=trial['records']
        for k in parts[:-1]:
            cur=cur[int(k)] if k.isdecimal() else cur[k]
        cur[parts[-1]]=value
        name=parts[0]
        expect(validators[TYPES[name]].is_valid(trial['records'][name]), 'shape-changed '+path)
        try:
            verify(trial,raw,edges)
        except ValueError as exc:
            expect(str(exc)==reason, f'{path}: expected {reason}, got {exc}')
        else:
            raise ValueError('mutation accepted: '+path)
    result=check_old_shapes(root,schema,baseline)
    return (f'linked records={len(TYPES)} state paths={len(MACHINES)} semantic negatives={len(changes)} '
            f'multi-project={check_projects()} {result}')


if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline-zip',type=Path,help='also validate probes against the archived v1.1 schema')
    print(check_handoffs(Path(__file__).resolve().parents[1],parser.parse_args().baseline_zip))
