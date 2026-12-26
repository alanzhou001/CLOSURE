// Compile-time checks lock the discriminated payload and view shapes.
import type { Command, Payload, View } from '../src/contract.generated'
const command: Command = { type: 'space.create', expected_version: null, payload: { name: '样本' } }
const payload: Payload<'space.create'> = command.payload
const spaceName: View<'spaces'>['data']['name'] = payload.name
// @ts-expect-error creating a Space takes no previous entity version
const illegal: Command = { ...command, expected_version: 4 }
// @ts-expect-error resource payloads are distinct
const unrelated: View<'agents'>['data'] = payload
void [spaceName, illegal, unrelated]
