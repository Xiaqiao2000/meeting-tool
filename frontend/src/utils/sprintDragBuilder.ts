import type {
  EventRemediationPlanType,
  SprintCandidate,
  SprintEventPlanRef,
  SprintEventTaskRef,
  SprintScope
} from '../api/types.ts'

export interface SprintPanelDraftEntry {
  projectId: number
  targetDate: string
  fullProject: boolean
  eventIds: number[]
  eventPlans: SprintEventPlanRef[]
  taskPairs: SprintEventTaskRef[]
  milestoneIds: number[]
  todoIds: number[]
}

export type SprintDragPayload =
  | { kind: 'project'; projectId: number }
  | { kind: 'event'; projectId: number; eventId: number }
  | { kind: 'event_plan'; projectId: number; eventId: number; plan: EventRemediationPlanType }
  | { kind: 'remediation_task'; projectId: number; eventId: number; taskId: number }
  | { kind: 'milestone'; projectId: number; milestoneId: number }
  | { kind: 'todo'; projectId: number; todoId: number }

export interface SprintProjectPatch {
  projectId: number
  version: number
  sprint_active: boolean
  sprint_target_date: string | null
  sprint_scope: SprintScope
}

function hasScopeSelection(scope: SprintScope): boolean {
  return Boolean(scope.event_ids?.length || scope.event_plans?.length || scope.task_ids?.length ||
    scope.milestone_ids?.length || scope.todo_ids?.length)
}

function compareSprintOrder(a: SprintCandidate, b: SprintCandidate) {
  const oa = a.sprint_scope?.order ?? 999999
  const ob = b.sprint_scope?.order ?? 999999
  return oa - ob || a.id - b.id
}

export function initDraftFromCandidates(candidates: SprintCandidate[]): SprintPanelDraftEntry[] {
  const active = candidates.filter((c) => c.sprint_active).sort(compareSprintOrder)
  const draft: SprintPanelDraftEntry[] = []
  for (const c of active) {
    const isEvents = c.group_kind === 'events'
    const sc = c.sprint_scope || {}
    const opts = c.scope_options || []
    let eventIds: number[] = []
    let eventPlans: SprintEventPlanRef[] = []
    let taskPairs: SprintEventTaskRef[] = []
    let milestoneIds: number[] = []
    let todoIds: number[] = []
    if (isEvents) {
      const validEids = new Set(opts.map((o) => o.id))
      const validPlanKeys = new Set<string>()
      const validTaskKeys = new Set<string>()
      for (const o of opts) {
        for (const pl of o.plans || []) {
          validPlanKeys.add(`${o.id}:${pl.plan}`)
          for (const t of pl.tasks || []) validTaskKeys.add(`${o.id}:${t.id}`)
        }
      }
      eventIds = (sc.event_ids || []).filter((id) => validEids.has(id))
      eventPlans = (sc.event_plans || [])
        .filter((p) => validPlanKeys.has(`${p.event_id}:${p.plan}`))
        .map((p) => ({ event_id: p.event_id, plan: p.plan }))
      taskPairs = (sc.task_ids || [])
        .filter((t) => validTaskKeys.has(`${t.event_id}:${t.task_id}`))
        .map((t) => ({ event_id: t.event_id, task_id: t.task_id }))
    } else {
      const validMids = new Set(opts.map((o) => o.id))
      const validTids = new Set<number>()
      for (const o of opts) {
        for (const t of o.tasks || []) validTids.add(t.id)
      }
      milestoneIds = (sc.milestone_ids || []).filter((id) => validMids.has(id))
      todoIds = (sc.todo_ids || []).filter((id) => validTids.has(id))
    }
    const scoped = isEvents
      ? eventIds.length > 0 || eventPlans.length > 0 || taskPairs.length > 0
      : milestoneIds.length > 0 || todoIds.length > 0
    // 整项目必须来自原本未限定的范围。最后一个选定项失效时，按移出冲刺处理。
    if (!scoped && hasScopeSelection(sc)) continue
    draft.push({
      projectId: c.id,
      targetDate: c.sprint_target_date || '',
      fullProject: !scoped,
      eventIds,
      eventPlans,
      taskPairs,
      milestoneIds,
      todoIds
    })
  }
  return draft
}

function cloneDraft(draft: SprintPanelDraftEntry[]): SprintPanelDraftEntry[] {
  return draft.map((d) => ({
    ...d,
    eventIds: [...d.eventIds],
    eventPlans: d.eventPlans.map((p) => ({ ...p })),
    taskPairs: d.taskPairs.map((t) => ({ ...t })),
    milestoneIds: [...d.milestoneIds],
    todoIds: [...d.todoIds]
  }))
}

export function dropPayloadIntoDraft(
  draft: SprintPanelDraftEntry[],
  candidates: SprintCandidate[],
  payload: SprintDragPayload
): SprintPanelDraftEntry[] {
  const cand = candidates.find((c) => c.id === payload.projectId)
  if (!cand || !cand.can_manage) return draft

  const next = cloneDraft(draft)
  let entry = next.find((e) => e.projectId === payload.projectId)
  if (!entry) {
    entry = {
      projectId: cand.id,
      targetDate: cand.sprint_target_date || '',
      fullProject: payload.kind === 'project',
      eventIds: [],
      eventPlans: [],
      taskPairs: [],
      milestoneIds: [],
      todoIds: []
    }
    next.push(entry)
  }

  if (payload.kind === 'project') {
    entry.fullProject = true
    entry.eventIds = []
    entry.eventPlans = []
    entry.taskPairs = []
    entry.milestoneIds = []
    entry.todoIds = []
    return next
  }

  // Narrowing from fullProject or adding to scoped project
  if (entry.fullProject) {
    entry.fullProject = false
  }

  if (payload.kind === 'event') {
    if (!entry.eventIds.includes(payload.eventId)) {
      entry.eventIds.push(payload.eventId)
    }
    // Whole event supersedes narrower plan/task picks on the same event
    entry.eventPlans = entry.eventPlans.filter((p) => p.event_id !== payload.eventId)
    entry.taskPairs = entry.taskPairs.filter((t) => t.event_id !== payload.eventId)
  } else if (payload.kind === 'event_plan') {
    if (entry.eventIds.includes(payload.eventId)) return next
    const exists = entry.eventPlans.some(
      (p) => p.event_id === payload.eventId && p.plan === payload.plan
    )
    if (!exists) {
      entry.eventPlans.push({ event_id: payload.eventId, plan: payload.plan })
    }
    // Remove individual task picks already covered by this event's plan
    const evOpt = cand.scope_options.find((o) => o.id === payload.eventId)
    const planOpt = evOpt?.plans?.find((pl) => pl.plan === payload.plan)
    const coveredIds = new Set((planOpt?.tasks || []).map((t) => t.id))
    if (coveredIds.size > 0) {
      entry.taskPairs = entry.taskPairs.filter(
        (t) => !(t.event_id === payload.eventId && coveredIds.has(t.task_id))
      )
    }
  } else if (payload.kind === 'remediation_task') {
    if (entry.eventIds.includes(payload.eventId)) return next
    const evOpt = cand.scope_options.find((o) => o.id === payload.eventId)
    const taskPlan = evOpt?.plans?.find((pl) => pl.tasks.some((t) => t.id === payload.taskId))?.plan
    if (
      taskPlan &&
      entry.eventPlans.some((p) => p.event_id === payload.eventId && p.plan === taskPlan)
    ) {
      return next
    }
    const exists = entry.taskPairs.some(
      (t) => t.event_id === payload.eventId && t.task_id === payload.taskId
    )
    if (!exists) {
      entry.taskPairs.push({ event_id: payload.eventId, task_id: payload.taskId })
    }
  } else if (payload.kind === 'milestone') {
    if (!entry.milestoneIds.includes(payload.milestoneId)) {
      entry.milestoneIds.push(payload.milestoneId)
    }
    const msOpt = cand.scope_options.find((o) => o.id === payload.milestoneId)
    const coveredTodoIds = new Set((msOpt?.tasks || []).map((t) => t.id))
    if (coveredTodoIds.size > 0) {
      entry.todoIds = entry.todoIds.filter((id) => !coveredTodoIds.has(id))
    }
  } else if (payload.kind === 'todo') {
    const parentMs = cand.scope_options.find((o) => (o.tasks || []).some((t) => t.id === payload.todoId))
    if (parentMs && entry.milestoneIds.includes(parentMs.id)) return next
    if (!entry.todoIds.includes(payload.todoId)) {
      entry.todoIds.push(payload.todoId)
    }
  }

  return next
}

export function removeChipFromDraft(
  draft: SprintPanelDraftEntry[],
  payload: SprintDragPayload
): SprintPanelDraftEntry[] {
  const next = cloneDraft(draft)
  const idx = next.findIndex((e) => e.projectId === payload.projectId)
  if (idx < 0) return next
  if (payload.kind === 'project') {
    next.splice(idx, 1)
    return next
  }
  const entry = next[idx]
  if (payload.kind === 'event') {
    entry.eventIds = entry.eventIds.filter((id) => id !== payload.eventId)
  } else if (payload.kind === 'event_plan') {
    entry.eventPlans = entry.eventPlans.filter(
      (p) => !(p.event_id === payload.eventId && p.plan === payload.plan)
    )
  } else if (payload.kind === 'remediation_task') {
    entry.taskPairs = entry.taskPairs.filter(
      (t) => !(t.event_id === payload.eventId && t.task_id === payload.taskId)
    )
  } else if (payload.kind === 'milestone') {
    entry.milestoneIds = entry.milestoneIds.filter((id) => id !== payload.milestoneId)
  } else if (payload.kind === 'todo') {
    entry.todoIds = entry.todoIds.filter((id) => id !== payload.todoId)
  }

  const empty =
    !entry.fullProject &&
    entry.eventIds.length === 0 &&
    entry.eventPlans.length === 0 &&
    entry.taskPairs.length === 0 &&
    entry.milestoneIds.length === 0 &&
    entry.todoIds.length === 0
  if (empty) {
    next.splice(idx, 1)
  }
  return next
}

export function reorderDraftProjects(
  draft: SprintPanelDraftEntry[],
  fromProjectId: number,
  toProjectId: number
): SprintPanelDraftEntry[] {
  if (fromProjectId === toProjectId) return draft
  const next = cloneDraft(draft)
  const fromIdx = next.findIndex((e) => e.projectId === fromProjectId)
  const toIdx = next.findIndex((e) => e.projectId === toProjectId)
  if (fromIdx < 0 || toIdx < 0) return draft
  const [moved] = next.splice(fromIdx, 1)
  next.splice(toIdx, 0, moved)
  return next
}

export function addAllOverdueToDraft(
  draft: SprintPanelDraftEntry[],
  candidates: SprintCandidate[]
): SprintPanelDraftEntry[] {
  let next = cloneDraft(draft)
  for (const c of candidates) {
    if (!c.can_manage) continue
    // A project already in fullProject mode already covers all its overdue items.
    const existing = next.find((e) => e.projectId === c.id)
    if (existing?.fullProject) continue
    if (c.group_kind === 'events') {
      for (const ev of c.scope_options || []) {
        for (const pl of ev.plans || []) {
          if (pl.overdue_count > 0) {
            next = dropPayloadIntoDraft(next, candidates, {
              kind: 'event_plan',
              projectId: c.id,
              eventId: ev.id,
              plan: pl.plan
            })
          }
        }
      }
    } else {
      for (const ms of c.scope_options || []) {
        if (ms.overdue_count > 0) {
          next = dropPayloadIntoDraft(next, candidates, {
            kind: 'milestone',
            projectId: c.id,
            milestoneId: ms.id
          })
        }
      }
    }
  }
  return next
}

export function serializeEntryScope(
  entry: SprintPanelDraftEntry,
  isEvents: boolean,
  order: number | null
): SprintScope {
  const scope: SprintScope = {}
  if (order !== null && order !== undefined) scope.order = order
  if (entry.fullProject) return scope
  if (isEvents) {
    if (entry.eventIds.length > 0) scope.event_ids = [...entry.eventIds]
    if (entry.eventPlans.length > 0) {
      scope.event_plans = entry.eventPlans.map((p) => ({ event_id: p.event_id, plan: p.plan }))
    }
    if (entry.taskPairs.length > 0) {
      scope.task_ids = entry.taskPairs.map((t) => ({ event_id: t.event_id, task_id: t.task_id }))
    }
  } else {
    if (entry.milestoneIds.length > 0) scope.milestone_ids = [...entry.milestoneIds]
    if (entry.todoIds.length > 0) scope.todo_ids = [...entry.todoIds]
  }
  return scope
}

function canonicalScopeJson(scope: SprintScope | undefined): string {
  const s = scope || {}
  return JSON.stringify({
    order: typeof s.order === 'number' ? s.order : null,
    event_ids: [...(s.event_ids || [])].sort((a, b) => a - b),
    event_plans: [...(s.event_plans || [])]
      .map((p) => `${p.event_id}:${p.plan}`)
      .sort(),
    task_ids: [...(s.task_ids || [])]
      .map((t) => `${t.event_id}:${t.task_id}`)
      .sort(),
    milestone_ids: [...(s.milestone_ids || [])].sort((a, b) => a - b),
    todo_ids: [...(s.todo_ids || [])].sort((a, b) => a - b)
  })
}

export function diffDraftToPatches(
  draft: SprintPanelDraftEntry[],
  candidates: SprintCandidate[],
  options: { preserveOrder?: boolean } = {}
): SprintProjectPatch[] {
  const patches: SprintProjectPatch[] = []
  const draftByPid = new Map<number, { entry: SprintPanelDraftEntry; order: number }>()
  draft.forEach((entry, idx) => draftByPid.set(entry.projectId, { entry, order: idx }))
  // 仅清理失效项或移除项目时，不重排其余项目，也不产生多余更新。
  const retained = candidates.filter(c => c.sprint_active && draftByPid.has(c.id)).sort(compareSprintOrder)
  const preserveOrder = options.preserveOrder || draft.every((entry, idx) => retained[idx]?.id === entry.projectId)

  for (const c of candidates) {
    if (!c.can_manage) continue
    const found = draftByPid.get(c.id)
    if (found) {
      const nextOrder = preserveOrder
        ? (typeof c.sprint_scope?.order === 'number' ? c.sprint_scope.order : null)
        : found.order
      const nextScope = serializeEntryScope(found.entry, c.group_kind === 'events', nextOrder)
      const nextTarget = found.entry.targetDate || null
      const changed =
        !c.sprint_active ||
        (c.sprint_target_date || null) !== nextTarget ||
        canonicalScopeJson(c.sprint_scope) !== canonicalScopeJson(nextScope)
      if (changed) {
        patches.push({
          projectId: c.id,
          version: c.version,
          sprint_active: true,
          sprint_target_date: nextTarget,
          sprint_scope: nextScope
        })
      }
    } else if (c.sprint_active) {
      patches.push({
        projectId: c.id,
        version: c.version,
        sprint_active: false,
        sprint_target_date: c.sprint_target_date || null,
        sprint_scope: {}
      })
    }
  }
  return patches
}
