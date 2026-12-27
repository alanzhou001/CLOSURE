declare module 'virtual:closure-guards' {
  import type { ValidateFunction } from 'ajv'
  type Guard<K extends keyof import('./contract.generated').Domain> = ValidateFunction<import('./contract.generated').Domain[K]>
  export const ModelDirectory: Guard<'ModelDirectory'>
  export const KeyHandle: Guard<'KeyHandle'>
  export const Command: Guard<'Command'>
  export const Resource: Guard<'Resource'>
  export const SnapshotView: Guard<'SnapshotView'>
  export const Event: Guard<'Event'>
  export const ConversationHistory: Guard<'ConversationHistory'>
  export const DialogueGateway: Guard<'DialogueGateway'>
  export const IdentityMaterials: Guard<'IdentityMaterials'>
  export const Csrf: Guard<'Csrf'>
  export const Preview: Guard<'Preview'>
  export const CommandResult: Guard<'CommandResult'>
  export const Error: Guard<'Error'>
  export const ArtifactRef: Guard<'ArtifactRef'>
}
