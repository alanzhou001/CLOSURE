import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createHash } from 'node:crypto'
import { resolve } from 'node:path'
import ts from 'typescript'
import Ajv2020 from 'ajv/dist/2020.js'
import addFormats from 'ajv-formats'

const file = name => readFileSync(new URL(`../../${name}`, import.meta.url))
const read = name => JSON.parse(file(name))
const schema = read('contracts/domain.schema.json')
const api = read('contracts/openapi.json')
const corpus = read('examples/schema-cases.json')
const fixture = read('examples/handoffs.json')
const states = read('contracts/states.json').transitions
const ajv = new Ajv2020({
  // Domain schemas contain x-* authorization annotations and conditional
  // branches that inherit their type from the surrounding object.
  strict: false, strictNumbers: true, allErrors: true, inlineRefs: false,
  coerceTypes: false, useDefaults: false, removeAdditional: false, ownProperties: true,
})
addFormats(ajv, { mode: 'full' })
ajv.addSchema(schema)
const validator = name => {
  const validate = ajv.getSchema(`${schema.$id}#/$defs/${name}`)
  assert.ok(validate, `No schema for ${name}`)
  return validate
}

const definitions = {
  delegate_lease: 'RunLease', delegate: 'Command', delegated: 'GraphView', continuation: 'Resource',
  probe: 'Capabilities', mission: 'Command', plan: 'PlanningSnapshot', proposal: 'PlanProposal',
  graph: 'Command', project_graph: 'GraphView', after_A: 'Resource', spec: 'AgentSpec',
  manifest: 'SnapshotManifest', context: 'ContextBundle', decision: 'Decision', claim: 'ClaimResult',
  lease: 'RunLease', finish: 'Finish', request: 'ReviewRequest', submit: 'Command',
  work: 'RunLease', effect: 'Effect', approval: 'ApprovalObject', resolve: 'Command',
  dispatch: 'RunLease', attempt: 'AttemptView', reconcile: 'Command', resume: 'RunLease',
}
const traces = {
  approval_confirmed: 'TaskState', review_reassigned: 'TaskState', delegation: 'TaskState',
  dispatch_confirmed: 'RunState', dispatch_lost: 'RunState', retry_after_review: 'TaskState',
  effect_confirmed: 'AttemptState', approval_consumed: 'ApprovalState', abandoned_review: 'ReviewState',
}

test('all 152 definitions compile and 369 JSON cases agree, including the failing pointer and rule', () => {
  assert.equal(schema.$schema, 'https://json-schema.org/draft/2020-12/schema')
  assert.equal(Object.keys(schema.$defs).length, 152)
  Object.keys(schema.$defs).forEach(validator)
  assert.equal(new Set(corpus.map(c => c.name)).size, 369)
  assert.equal(corpus.length, 369)
  assert.equal(corpus.filter(c => c.valid).length, 259)
  for (const { name, valid, data, error, definition } of corpus) {
    const validate = validator(definition)
    assert.equal(validate(data), valid, name)
    if (!valid) {
      assert.ok(validate.errors.some(e => e.keyword === error.keyword && e.instancePath === error.pointer),
        `${name}: expected ${error.keyword} at ${error.pointer}`)
    }
  }
})

test('all 11 incompatible legacy messages rejected', () => {
  const incompatible = read('examples/v11-probes.json')
  assert.equal(incompatible.length, 11)
  assert.equal(new Set(incompatible.map(c => c.definition)).size, 11)
  for (const { definition, data } of incompatible) assert.equal(validator(definition)(data), false, definition)
})

test('57 command declarations agree on allowed callers, minimum phase and payload type', () => {
  const matrix = read('contracts/commands.json')
  assert.equal(matrix.version, api.info.version)
  const commands = schema.$defs.Command.oneOf
  assert.equal(commands.length, 57)
  assert.deepEqual(commands.map(branch => branch.properties.type.const).sort(), Object.keys(matrix.commands).sort())
  for (const branch of commands) {
    const rule = matrix.commands[branch.properties.type.const]
    assert.deepEqual(branch['x-allowed-principals'], rule.principals)
    assert.equal(branch['x-phase'], rule.min_phase)
    assert.equal(branch['x-scope-by'], rule.scope_by)
    assert.equal(branch['x-live-guard'], rule.live_guard)
    assert.equal(branch.properties.payload.$ref, '#/$defs/' + rule.payload)
  }
  assert.equal(Object.keys(api.paths).length, 31)
  assert.deepEqual(api.paths['/reviews/{review_id}/evidence/{id}'].get.security, [{ ownerSession: [] }, { m4OwnerSession: [] }])
  assert.equal(api.components.securitySchemes.ownerSession.name, 'closure_session')
  assert.equal(api.components.securitySchemes.m4OwnerSession.name, 'closure_m4_session')
  for (const path of Object.values(api.paths)) for (const op of Object.values(path)) {
    if (op.operationId==='addNativeCredential') assert.deepEqual(op.security,[{m4OwnerSession:[],csrf:[]}])
    else if (op['x-phase'] === 'M4') assert.deepEqual(op.security, [{ m4OwnerSession: [] }])
    if (path.post) for (const option of op.security) {
      if ('ownerSession' in option || 'm4OwnerSession' in option) assert.deepEqual(option.csrf, [])
    }
  }
  assert.deepEqual(api.paths['/worker/targets/{target_kind}/{id}'].get.security, [{ runToken: [] }])
})

test('28 handoffs and 9 state traces meet the contract', () => {
  assert.deepEqual(Object.keys(fixture.records).sort(), Object.keys(definitions).sort())
  for (const [key, kind] of Object.entries(definitions)) {
    assert.ok(validator(kind)(fixture.records[key]), key)
  }
  assert.deepEqual(Object.keys(fixture.traces).sort(), Object.keys(traces).sort())
  for (const [key, machine] of Object.entries(traces)) {
    const path = fixture.traces[key]
    assert.ok(path.length > 1)
    path.slice(1).forEach((next, index) => assert.ok(states[machine][path[index]].includes(next), key))
  }
})

test('TypeScript accepts the 259 positive examples and all 28 handoffs as literal inputs', () => {
  // Type-check in memory. Fixture bodies are never compiled into the app.
  const checks = [
    ...corpus.filter(c => c.valid),
    ...Object.entries(definitions).map(([key, definition]) => ({ definition, data: fixture.records[key] })),
  ].map(({ data, definition }) => `(${JSON.stringify(data)}) satisfies Contract.${definition}`)
  const source = `import type * as Contract from './src/contract.generated';\n${checks.join(';\n')}`
  const options = { strict: true, noEmit: true, skipLibCheck: true, types: [], target: ts.ScriptTarget.ES2022,
    module: ts.ModuleKind.ESNext, moduleResolution: ts.ModuleResolutionKind.Bundler }
  const host = ts.createCompilerHost(options)
  const virtual = resolve('__closure_contract_check.ts')
  const original = host.getSourceFile.bind(host)
  host.getSourceFile = (path, ...args) => path === virtual
    ? ts.createSourceFile(path, source, ts.ScriptTarget.ES2022)
    : original(path, ...args)
  const diagnostics = ts.getPreEmitDiagnostics(ts.createProgram([virtual], options, host))
  assert.equal(diagnostics.length, 0, ts.formatDiagnostics(diagnostics, host).slice(0, 2000))
})

const sha = value => createHash('sha256').update(value).digest('hex')
// The fixture uses plain ASCII keys and integer-only data.
function fixtureDigest(value) {
  return sha(JSON.stringify(value, (_, item) =>
    item && typeof item === 'object' && !Array.isArray(item)
      ? Object.fromEntries(Object.keys(item).sort().map(key => [key, item[key]]))
      : item))
}

test('graph IDs, input materials, claim and review stay bound across client handoffs', () => {
  const r = fixture.records
  const { A, B } = fixture.id_map
  const graph = r.project_graph
  assert.deepEqual(graph.nodes, [A, B])
  assert.deepEqual(graph.edges, [{ from_task_id: A, to_task_id: B }])
  assert.equal(r.graph.expected_version, r.plan.version)
  assert.equal(graph.revision, r.plan.graph_revision + 1)
  assert.deepEqual(r.proposal.graph, r.graph.payload)
  assert.deepEqual(r.after_A.data.accepted_keys, ['calculation'])
  assert.equal(r.after_A.data.complete, false)
  assert.deepEqual(r.context.input_evidence, r.manifest.input_evidence)
  assert.deepEqual(r.context.input_evidence.map(item => item.sha256),
    [sha(file('examples/m1-reproduction/v1.csv')), sha(fixture.source_body)])
  const { manifest_hash, stale, ...inputs } = r.manifest
  assert.equal(stale, false)
  assert.equal(manifest_hash, fixtureDigest(inputs))
  assert.equal(r.lease.binding.input_manifest_hash, manifest_hash)
  assert.equal(r.request.input_manifest_hash, manifest_hash)
  assert.deepEqual(r.decision.chosen.estimate, r.lease.binding.cost_caps)
  assert.equal(r.lease.task_id, A)
  assert.equal(r.lease.run_id, r.claim.lease.run_id)
  assert.equal(r.finish.run_id, r.claim.lease.run_id)
  assert.equal(r.finish.fence, r.claim.lease.fence)
  assert.equal(r.request.target_run_id, r.finish.run_id)
  assert.notEqual(r.request.reviewer_id, r.lease.agent_id)
  assert.equal(r.request.evidence[0].sha256, sha(fixture.output_utf8))
  const fields = ['task_id', 'target_run_id', 'graph_revision', 'snapshot_id', 'criteria_version',
    'policy_version', 'input_manifest_hash', 'required_checks', 'evidence']
  assert.equal(r.request.manifest_hash, fixtureDigest(Object.fromEntries(fields.map(k => [k, r.request[k]]))))
  assert.equal(r.submit.payload.manifest_hash, r.request.manifest_hash)
  assert.deepEqual(r.submit.payload.checks.map(c => c.key).sort(), r.request.required_checks.map(c => c.key).sort())
})

test('delegation, gateway ownership, approval and reconciliation stay linked', () => {
  const r = fixture.records
  const { child_task_id, resume_task_id } = r.continuation.data
  assert.equal(r.delegate.payload.parent_task_id, r.delegate_lease.task_id)
  assert.deepEqual(r.delegated.nodes, [child_task_id, resume_task_id, fixture.id_map.B])
  assert.deepEqual([r.work, r.dispatch, r.resume].map(x => x.segment_kind), ['work', 'dispatch', 'resume'])
  assert.equal(new Set([r.work, r.dispatch, r.resume].map(x => x.run_id)).size, 3)
  assert.equal(r.work.execution_round_id, r.dispatch.execution_round_id)
  assert.equal(r.resume.execution_round_id, r.work.execution_round_id)
  assert.ok(fixture.workers.gateway.includes(r.dispatch.worker_id))
  assert.ok(!fixture.workers.business.includes(r.dispatch.worker_id))
  assert.equal(r.resolve.payload.action_digest, fixtureDigest(r.approval))
  assert.equal(r.dispatch.dispatch_intent_id, r.approval.intent_id)
  assert.equal(r.reconcile.payload.run_id, r.dispatch.run_id)
  assert.equal(r.reconcile.payload.items[0].attempt_id, r.attempt.id)
  assert.equal(r.resume.actions[0].state, 'confirmed')
  assert.deepEqual(r.resume.actions[0].receipt, r.reconcile.payload.items[0].evidence[0])
})
