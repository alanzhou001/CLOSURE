import react from '@vitejs/plugin-react'
import { defineConfig, type Plugin } from 'vite'
import { build } from 'esbuild'
import { Ajv2020 } from 'ajv/dist/2020.js'
import addFormats from 'ajv-formats'
import standalone from 'ajv/dist/standalone/index.js'
import { readFileSync } from 'node:fs'

// Generate runtime guards at build time. No eval or fixture/Node dependencies
// in production. The schema is local and must never be supplied by a client.
function checks(): Plugin {
  const name = 'virtual:closure-guards'
  const intake = 'virtual:closure-intake'
  const actions = 'virtual:closure-actions'
  return {
    name,
    resolveId: id => id === name || id === actions || id === intake ? '\0' + id : undefined,
    async load(id) {
      if (id !== '\0' + name && id !== '\0' + actions && id !== '\0' + intake) return
      const file = new URL('../contracts/domain.schema.json', import.meta.url)
      const schema = JSON.parse(readFileSync(file, 'utf8'))
      const ajv = new Ajv2020({
        strict: false, strictNumbers: true, ownProperties: true, discriminator: true,
        inlineRefs: false, code: { source: true, esm: true },
      })
      addFormats(ajv, { mode: 'full' })
      // Select a single branch for tagged unions. Commands load only when writing or previewing.
      Object.assign(schema.$defs.Resource, { type: 'object', discriminator: { propertyName: 'kind' } })
      Object.assign(schema.$defs.Command, { type: 'object', discriminator: { propertyName: 'type' } })
      ajv.addSchema(schema)
      const names = id === '\0' + actions ? ['Command'] : id === '\0' + intake ? ['IntakeDetail', 'PlanningQuote'] : ['ModelDirectory', 'KeyHandle', 'Resource', 'SnapshotView', 'Event', 'Csrf', 'IdentityMaterials', 'DialogueGateway', 'ConversationHistory', 'Preview', 'CommandResult', 'Error', 'ArtifactRef']
      const exported = Object.fromEntries(names.map(k => [k, schema.$id + '#/$defs/' + k]))
      const contents = standalone(ajv, exported)
      const result = await build({
        write: false, stdin: { contents, resolveDir: process.cwd() },
        format: 'esm', bundle: true, target: 'es2022',
      })
      return result.outputFiles[0].text
    },
  }
}

export default defineConfig({
  plugins: [react(), checks()],
  server: { host: '127.0.0.1', strictPort: true },
  preview: { host: '127.0.0.1' },
  build: {
    target: 'es2022', license: { fileName: 'THIRD_PARTY_NOTICES.md' },
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (id.includes('virtual:closure-guards')) return 'contract-guards'
          if (id.includes('virtual:closure-intake')) return 'intake-guards'
          if (id.includes('virtual:closure-actions')) return 'command-guards'
          if (id.includes('@xyflow')) return 'graph'
        },
      },
    },
    // Standalone schema validators are intentionally generated, static code.
    chunkSizeWarningLimit: 1250,
  },
})
