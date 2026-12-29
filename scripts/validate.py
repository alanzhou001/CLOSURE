#!/usr/bin/env python3
"""Read-only CLOSURE 1.6.0 handoff validator. No runtime or provider tests."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

sys.dont_write_bytecode = True
from check_plan import check_plan, FEATURE_PHASE
from jsonschema import Draft202012Validator, FormatChecker
from openapi_spec_validator import validate as check_openapi

ROOT = Path(__file__).resolve().parents[1]
SUBSYSTEMS = ('Goal', 'Cognition', 'Decision', 'Composition', 'Execution',
              'Knowledge', 'Verification', 'Kernel')
SUITES = ['contracts/domain.schema.json', 'contracts/openapi.json',
          'contracts/commands.json', 'contracts/states.json', 'contracts/tasks.json',
          'examples/schema-cases.json', 'examples/m1-reproduction/oracle.json']


def require(value, message):
    if not value:
        raise ValueError(message)


def unique(pairs):
    result = {}
    for k, v in pairs:
        require(k not in result, f'duplicate JSON key {k}')
        result[k] = v
    return result


def load(path):
    return json.loads(path.read_text(encoding='utf8'), object_pairs_hook=unique)


def walk(value):
    if isinstance(value, dict):
        if '$ref' in value:
            yield value['$ref']
        for item in value.values():
            yield from walk(item)
    if isinstance(value, list):
        for item in value:
            yield from walk(item)


def check_manifest(root):
    entries = {}
    for row in (root/'SHA256SUMS.txt').read_text(encoding='utf8').splitlines():
        raw, name = row.split('  ', 1)
        path = (root/name).resolve()
        require(path.is_relative_to(root.resolve()) and name not in entries, name)
        require(path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == raw,
                f'checksum mismatch: {name}')
        entries[name] = raw
    expected = {str(p.relative_to(root)) for p in root.rglob('*') if p.is_file()
                and '__pycache__' not in p.parts and not p.name.startswith('.')
                and p != root/'SHA256SUMS.txt'}
    require(set(entries) == expected, f'manifest difference: {set(entries) ^ expected}')
    return len(entries)


def leaves(errors):
    for err in errors:
        tokens = [str(x).replace('~', '~0').replace('/', '~1') for x in err.absolute_path]
        yield (''.join('/' + v for v in tokens), err.validator)
        yield from leaves(err.context)


def check_examples(schema, samples, commands, kinds):
    fmt = FormatChecker()
    require(not fmt.conforms('2026-02-30T00:00:00Z', 'date-time'), 'date-time checker disabled')
    require(not fmt.conforms('bad-id', 'uuid'), 'UUID checker disabled')
    names, tested, views = set(), set(), set()
    command_sets = {True: set(), False: set()}
    validators = {d: Draft202012Validator({**schema, '$ref': '#/$defs/'+d}, format_checker=fmt)
                  for d in schema['$defs']}
    positives = 0
    for case in samples:
        name, root, data, valid = (case[x] for x in ['name', 'definition', 'data', 'valid'])
        require(name not in names and type(valid) is bool, f'bad sample: {name}')
        names.add(name)
        errors = list(validators[root].iter_errors(data))
        require(valid == (not errors), f'{name}: unexpected validation result {errors[:1]}')
        if valid:
            positives += 1
            tested.add(root)
            if root == 'Resource':
                views.add(data['kind'])
        else:
            target = case['error']
            # Ignore diagnostics belonging to other types in a discriminated union.
            tag = {'Command': 'type', 'Resource': 'kind'}.get(root)
            if tag:
                branches = [b for b in schema['$defs'][root]['oneOf']
                            if b['properties'][tag]['const'] == data.get(tag)]
                if branches:
                    require(len(branches) == 1, f'{name}: ambiguous discriminator')
                    specific = Draft202012Validator({**schema, **branches[0]}, format_checker=fmt)
                    errors = list(specific.iter_errors(data))
                else:
                    require(target == {'pointer': '/'+tag, 'keyword': 'const'},
                            f'{name}: unknown discriminator needs its own diagnostic')
            require((target['pointer'], target['keyword']) in leaves(errors),
                    f'{name}: expected pointer/keyword not observed')
        if root == 'Command':
            command_sets[valid].add(data['type'])
            if name.startswith(('accept/', 'reject/')):
                require(name.split('/')[1] == data['type'] and valid == name.startswith('accept/'),
                        f'{name}: wrong command case')
    require(command_sets[True] == command_sets[False] == commands.keys(), 'command samples')
    require(all(prefix+k in names for k in commands for prefix in ('accept/','reject/')),
            'missing paired sample')
    require(views == kinds, 'projection examples incomplete')
    require(tested == validators.keys(), f'definitions without direct positive case {validators.keys()-tested}')
    require(all(f'C{i:02d}' in names for i in range(1,17)), 'missing audit probes')
    return f'examples={len(samples)} positive={positives} negative={len(samples)-positives} audit=C01-C16'


def check_state_edges(defs, edges):
    names = {'AgentState','TaskState','RunState','ScopeState','ApprovalState','ReviewState','AttemptState','TurnState','IntakeState','ProposalState'}
    require(edges.keys() == names, 'state machine coverage')
    for name, graph in edges.items():
        require(set(defs[name]['enum']) == graph.keys(), name)
        for source, targets in graph.items():
            require(len(set(targets)) == len(targets) and set(targets) <= graph.keys()
                    and source not in targets, f'{name}.{source}')
    for n, finals in {'RunState':'succeeded failed cancelled yielded unknown',
                      'TaskState':'failed succeeded cancelled', 'AgentState':'archived',
                      'ReviewState':'pass fail abstain superseded',
                      'ApprovalState':'denied consumed expired revoked',
                      'TurnState':'completed cancelled failed unknown', 'AttemptState':'confirmed no_effect'}.items():
        require(all(not edges[n][k] for k in finals.split()), f'{n}: terminal mutation')
    require([k for k,v in edges['TaskState'].items() if 'succeeded' in v] == ['verifying'],
            'Task success must come from verifying')
    require('verifying' in edges['TaskState']['pending'] and 'yielded' in edges['RunState']['running'],
            'missing recovery transition')
    require(set(edges['ApprovalState']['approved']) == {'consumed','expired','revoked'},
            'invalid approval transition')
    require('consumed' not in edges['ApprovalState']['pending'], 'direct approval consumption')


def read_tables(doc, pattern):
    result = []
    for line in doc.splitlines():
        if re.match(pattern, line):
            result.append([s.strip() for s in line.strip('|').split('|')])
    return result


M4_COMMANDS = {
    "mandate.configure": "T42",
    "participation.role": "T42",
    "participation.reader": "T44",
    "facet.index": "T44",
    "disclosure.grant": "T44",
    "disclosure.revoke": "T44",
    "retrieval.freeze": "T44",
    "recipe.propose": "T45",
    "recipe.check": "T45",
    "recipe.rollback": "T45",
    "recipe.license": "T45",
    "recipe.invoke": "T45",
    "signal.consult": "T46",
    "signal.decide": "T46",

    "account.configure": "T26",
    "connection.configure": "T26",
    "intake.open": "T28",
    "proposal.create": "T28",
    "intake.save": "T28",
    "proposal.submit": "T28",
    "intake.plan": "T29",
    "intake.cancel": "T29",
    "proposal.return": "T30",
    "proposal.expire": "T30",
    "proposal.approve_apply": "T30",
    "delivery.decide": "T32",

    "identity.create": "T25", "identity.revise": "T25", "space.contact": "T25",
    "conversation.open": "T27", "conversation.draft": "T27", "conversation.handoff": "T27",
    "turn.request": "T27", "turn.cancel": "T27",
    "connection.register": "T26", "connection.probe": "T26", "connection.revoke": "T26", "identity.route": "T26",
    "participation.bind": "T25", "participation.revoke": "T25",
}
M4_VIEWS = {'mandates', 'facets', 'disclosures', 'retrievals', 'recipes', 'licenses', 'invocations', 'signals', 'model_accounts', 'intakes', 'proposals', 'applications', "identities", "participations", "connections", "turns", "conversations"}
M4_READS = {'getPortfolio', 'getModelDirectory', 'addNativeCredential', 'getIntake', 'getPlanningQuote', "getIdentityMaterials", "getDialogueGateway", "getConversation"}


def check_contracts(root, docs):
    for extra in ('examples/handoffs.json','examples/v11-probes.json'):
        load(root/extra)
    schema, api, permissions, state, plan, samples, _ = (load(root/p) for p in SUITES)
    m4 = load(root/'contracts/m4-tasks.json')
    require(m4['version']==api['info']['version'] and m4['baseline']=='de34251403f11db611ef531903ebae890d6f85cc',
            'M4 baseline')
    require(m4['team_baseline']=='5b59c37cb210add0d434cbcd9b3526d0733e41ec', 'M5 baseline')
    require(m4['portfolio_baseline']=='ca2af5af108ce9188b0d720fee745ac1b95488d5', 'M6 baseline')
    require(list(m4['work'])==[f'M4-0{i}' for i in range(10)] + [f'M5-0{i}' for i in range(1,9)] + [f'M6-0{i}' for i in range(1,8)], 'M4/M5/M6 scope')
    dependencies=[[],['M4-00'],['M4-00'],['M4-01','M4-02'],['M4-01'],['M4-03','M4-04'],['M4-05'],
                  ['M4-02','M4-04'],['M4-07'],['M4-06','M4-08'],['M4-09'],['M5-01'],['M5-01'],
                  ['M5-02','M5-03'],['M5-04'],['M5-03','M4-08'],['M5-01','M4-08'],['M5-05','M5-06','M5-07']] + [['M5-08'], ['M6-01'], ['M6-01'], ['M6-03'], ['M6-02', 'M6-03'], ['M6-02', 'M6-03'], ['M6-04', 'M6-05', 'M6-06']]
    for i, row in enumerate(m4['work'].values()):
        require(row['offline'] and row['after']==dependencies[i] and
                row['gate']==f'T{24+i}' and row['online']==(i in (2,3,5,7,9,10,11,12,14,15,16,17,22,24)), 'M4/M5/M6 prerequisites or gate')
        for p in row['offline']:
            require((root/p).is_file() and row['gate'] in (root/p).read_text().upper(), 'missing gate '+p)
    require([v['gate'] for v in m4['diagnostics']]==['T43'] and
            all((root/p).is_file() for v in m4['diagnostics'] for p in v['offline']), 'capacity diagnostics')
    require(all((root/p).is_file() for p in m4['live_evidence']), 'missing M4 live driver')
    defs = schema['$defs']
    require(permissions['version']==state['version']=='1.6.0', 'version mismatch')
    require(schema['$id']=='urn:closure:domain:1.6.0', 'domain schema version')
    require(plan.get('package_version')=='1.1.1','plan release mismatch')
    for doc, prefix in [(schema,'#/$defs/'), (api,'./domain.schema.json#/$defs/')]:
        for link in walk(doc):
            require(link.startswith(prefix) and link[len(prefix):] in defs, f'bad reference {link}')
    Draft202012Validator.check_schema(schema)
    check_state_edges(defs,state['transitions'])
    require(api['openapi']=='3.1.0' and api['info']['version']=='1.6.0'
            and api['servers']==[{'url':'/api/v1'}], 'OpenAPI header')
    check_openapi(api,base_uri=(root/'contracts/openapi.json').resolve().as_uri())
    matrix = permissions['commands']
    branches = defs['Command']['oneOf']
    check_rows = []
    who = dict(ownerSession='O',runToken='R',internalVerifier='V',workerToken='W',evidenceToken='E')
    for branch in branches:
        props = branch['properties']
        key = props['type']['const']
        row = matrix[key]
        require(props['payload']['$ref']=='#/$defs/'+row['payload'], key)
        for label, field in [('x-phase','min_phase'),('x-allowed-principals','principals'),
                             ('x-scope-by','scope_by'),('x-live-guard','live_guard')]:
            require(branch[label]==row[field], f'{key}: {field} drift')
        if key in M4_COMMANDS:
            require(row["min_phase"] == "M4" and row["principals"] == ["ownerSession"]
                    and row["tests"] == [M4_COMMANDS[key]], key)
        else:
            require(row['min_phase'] == ('M3' if key.startswith('schedule.') else 'M1'), key)
            require(set(row['tests']) <= plan['test_gate'].keys() and row['tests'],key)
        roles = '/'.join(who[v] for v in row['principals'])
        check_rows.append([key,row['payload'],roles,row['min_phase']+(' *' if row['live_guard'] else ''),
                           row['target'],row['cas'],','.join(row['tests'])])
    require(len(branches)==len(matrix)==32+len(M4_COMMANDS) and M4_COMMANDS.keys()<=matrix.keys() and {r[0] for r in check_rows}==matrix.keys(), 'command coverage')
    require(check_rows == read_tables(docs,r'^\| [a-z_]+\.[a-z_]+ \|'), '04 command table drift')
    run_allowed = {k for k,v in matrix.items() if 'runToken' in v['principals']}
    require(run_allowed=={'agent.create','graph.revise','team.create','team.member',
                         'message.send','knowledge.propose','task.delegate'}, 'unauthorized run command')
    require(run_allowed<=set(defs['RunCredential']['properties']['allowed_actions']['items']['enum']),
            'missing grant action')
    kinds = {b['properties']['kind']['const'] for b in defs['Resource']['oneOf']}
    require(len(kinds)==len(defs['Resource']['oneOf'])==32+len(M4_VIEWS) and M4_VIEWS<=kinds,'resource kinds')
    listed = re.search(r'当前的 (\d+) 个资源种类为 ([a-z_、]+)。', docs)
    require(listed and int(listed[1])==len(kinds)==len(listed[2].split('、'))
            and set(listed[2].split('、'))==kinds,'04 resource list drift')
    for scheme, name in [('ownerSession','closure_session'),('m4OwnerSession','closure_m4_session')]:
        entry = api['components']['securitySchemes'][scheme]
        require(entry['in']=='cookie' and entry['name']==name and entry['type']=='apiKey',scheme)
    ops = set()
    table = []
    for path,methods in api['paths'].items():
        for method,op in methods.items():
            key=op['operationId']
            require(key not in ops and op['x-phase']==('M4' if key in M4_READS else 'M1'), f'bad operation {key}')
            if key=='addNativeCredential':
                require(op['security']==[{'m4OwnerSession':[],'csrf':[]}] and method=='post',key)
            elif key in M4_READS:
                require(op["security"]==[{"m4OwnerSession":[]}] and method=='get', key)
            else:
                expected = []
                for group in op["security"]:
                    if 'm4OwnerSession' not in group:
                        expected.append(group)
                    if 'ownerSession' in group:
                        expected.append({('m4OwnerSession' if k=='ownerSession' else k):v for k,v in group.items()})
                require(op['security']==expected, 'owner session alternatives '+key)
            ops.add(key)
            params = {(v['in'],v['name']):v for v in op['parameters']}
            require({b for a,b in params if a=='path'}==set(re.findall(r'{([^}]+)}',path)),path)
            require(params['header','X-Closure-Contract']['required'] and
                    params['header','X-Closure-Contract']['schema']['const']=='1.6.0',key)
            if method=='post':
                idem=key not in {'previewCommand','exchangeWorker','pairOwner','bootstrapWorker'}
                require(idem == bool(params.get(('header','Idempotency-Key'),{}).get('required')),key)
                for sec in op['security']:
                    if 'ownerSession' in sec or 'm4OwnerSession' in sec:
                        require('csrf' in sec and ('header','Origin') in params,key)
            if '{kind}' in path:
                require(set(params['path','kind']['schema']['enum'])==kinds and
                        set(op['x-kind-phase'])==kinds and all(op['x-kind-phase'][v]=='M4' for v in M4_VIEWS) and op['x-kind-phase']['schedules']=='M3',key)
            roles='/'.join(dict.fromkeys('O' if 'm4OwnerSession' in q else who[next(iter(q))]
                                          for q in op['security'])) or '一次性材料'
            req=op.get('requestBody',{}).get('content',{}).get('application/json',{}).get('schema',{}).get('$ref','—').split('/')[-1]
            out=op['responses'].get('200',{}).get('content',{}).get('application/json',{}).get('schema',{}).get('$ref','').split('/')[-1]
            if not out:
                out='204 + Cookie' if key=='pairOwner' else 'SSE Event' if key=='streamEvents' else 'bytes'
            table.append([method.upper(),path,key,roles,req,out])
    require(len(ops)==24+len(M4_READS) and M4_READS<=ops and read_tables(docs,r'^\| (GET|POST) \|')==table, '04 HTTP table drift')
    effect=api['paths']['/worker/effect']['post']
    require(effect['x-mode-phase']=={'simulated':'M1','live':'M2'} and effect['security']==[{'runToken':[]}],
            'effect phase or identity')
    for k in ('/commands','/preview'):
        require(api['paths'][k]['post']['security']==[{'ownerSession':[],'csrf':[]},{'m4OwnerSession':[],'csrf':[]},{'runToken':[]}],k)
    require(set(defs['Error']['properties']['code']['enum'])==
            {n for codes in api['x-error-map'].values() for n in codes},'error codes')
    features=read_tables((root/'docs/01-PRD.md').read_text(encoding='utf8'),r'^\| F\d+ \|')
    require(len(features)==11 and {r[0] for r in features}==plan['features'].keys(),'PRD coverage')
    for f, _, phase, tests in features:
        require(phase==FEATURE_PHASE[f] and tests.split(',')==plan['features'][f],f)
    print(f'PASS Draft 2020-12 definitions={len(defs)} state machines={len(state["transitions"])}')
    print(f'PASS OpenAPI 3.1 operations={len(ops)} commands={len(matrix)} projections={len(kinds)}')
    print('PASS',check_examples(schema,samples,matrix,kinds))


def check_docs(root):
    folder=root/'docs/subsystems'
    wanted={f'{i:02d}-{name}.md' for i,name in enumerate(SUBSYSTEMS,1)}
    require({p.name for p in folder.glob('*.md')}==wanted, 'eight subsystem files')
    for ref in ['README.md','docs/02-Architecture.md']:
        page=(root/ref).read_text(encoding='utf8')
        require(all(f'subsystems/{name}' in page for name in wanted), f'incomplete index {ref}')
    links=0
    docs=[root/k for k in ['README.md']]+list((root/'docs').rglob('*.md'))
    for doc in docs:
        body=doc.read_text(encoding='utf8')
        require(body.count('```')%2==0, f'unclosed code fence {doc}')
        content=re.sub(r'```.*?```','',body,flags=re.S)
        columns=None
        for line in content.splitlines():
            if not line.startswith('|'):
                columns=None
                continue
            if columns is None:
                columns=line.count('|')
            require(columns==line.count('|'),f'column mismatch {doc} {line[:60]}')
        for target in re.findall(r'\]\(([^)]+)\)',content):
            if target.startswith(('https://','http://','#','mailto:')):
                continue
            file=(doc.parent/target.split('#')[0]).resolve()
            require(file.is_relative_to(root.resolve()) and file.is_file(),f'{doc}: bad link {target}')
            links+=1
    return f'Markdown={len(docs)} subsystems=8 local links={links}'


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--content-only',action='store_true',help='check editable documents without release hashes')
    args=parser.parse_args()
    if not args.content_only:
        print(f'PASS SHA256 entries={check_manifest(ROOT)}')
    print('PASS',check_docs(ROOT))
    print('PASS',check_plan(ROOT))
    check_contracts(ROOT,(ROOT/'docs/04-Interfaces.md').read_text(encoding='utf8'))
    from check_handoffs import check_handoffs
    print('PASS',check_handoffs(ROOT))
    print('LIMIT Static checks only. T01-T48 application, provider and elapsed-time tests are separate.')


if __name__=='__main__':
    main()
