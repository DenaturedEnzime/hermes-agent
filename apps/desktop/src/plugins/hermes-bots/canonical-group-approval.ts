import type { CanonicalPendingAction } from './canonical-groups'

const text = (value: unknown) => (typeof value === 'string' ? value.trim() : '')

/** What an approval would allow. Allow once is offered only for this exact pending request and
 *  only when it shows a command: a description alone, or a synthetic tool label with no
 *  description, authorizes nothing. */
export function canonicalApprovalPreview(action: CanonicalPendingAction) {
  const approval = action.approval
  const actualCommand = text(approval?.command)
  const description = text(approval?.description)
  // A real command can start like a synthetic tool label ("<tool> (…)"), so it's shown either way.
  const labelled = /^<[^>]+> \(/.test(actualCommand)

  const matching = Boolean(text(action.request_id)) &&
    (!approval?.request_id || approval.request_id === action.request_id) &&
    (!approval?.prompt_id || approval.prompt_id === action.request_id)

  return { actualCommand, description, reviewable: matching && Boolean(actualCommand && (!labelled || description)) }
}
