import type { Expr } from './wiki-operational-rules'
import type { WikiRuleRevision } from './wiki-api'

export function inputNode(domain: string, roles: Record<string, string> = {}, name?: string): Expr {
  if (name && roles[name] === domain) return { kind: 'role', name }
  if (domain.startsWith('quantity:')) return { kind: 'const', value: { kind: 'quantity', decimal: '0', unit: domain.slice(9) } }
  if (domain.startsWith('many:')) return { kind: 'const', value: { kind: 'collection', members: [] } }
  if (domain === 'boolean') return { kind: 'const', value: { kind: 'boolean', value: true } }
  if (domain === 'text') return { kind: 'const', value: { kind: 'text', value: '' } }
  return { kind: 'const', value: { kind: 'ref', ref: { kind: domain.replace(/^ref:/, ''), id: '' } } }
}

export function invokeNode(revision: WikiRuleRevision, roles: Record<string, string>, output?: string): Expr {
  return { kind: 'call', clause: crypto.randomUUID(), operator: 'O24', args: [], bindings: {
    definition: { kind: 'const', value: { kind: 'ref', ref: { id: revision.id, kind: 'definition_revision' } } },
    ...Object.fromEntries(Object.entries(revision.definition.roles).map(([name, domain]) => [name, inputNode(domain, roles, name)])),
    ...(output === undefined ? {} : { output: { kind: 'const', value: { kind: 'text', value: output } } } as Record<string, Expr>),
  } }
}

export function outputDomain(node: Expr, roles: Record<string, string>): string {
  if (node.kind === 'role') return roles[node.name] ?? 'text'
  if (node.kind === 'const') {
    const value = node.value
    if (value.kind === 'quantity') return 'quantity:' + value.unit
    if (value.kind === 'ref') return value.ref?.kind ?? 'text'
    if (value.kind === 'collection') return 'many:' + (value.members?.[0] ? outputDomain({ kind: 'const', value: value.members[0] }, roles) : 'text')
    return value.kind
  }
  if (node.kind === 'call') {
    if (node.operator.startsWith('O03') || ['O04', 'O05', 'O06', 'O07', 'O04.at_least'].includes(node.operator)) return 'boolean'
    if (node.operator === 'O08' && node.bindings.unit?.kind === 'const') return 'quantity:' + node.bindings.unit.value.value
    if (node.operator === 'O15') {
      const first = outputDomain(node.args[1], roles)
      return first === 'many:text' ? outputDomain(node.args[2], roles) : first
    }
    if (node.args[0]) return outputDomain(node.args[0], roles)
  }
  return 'text'
}
