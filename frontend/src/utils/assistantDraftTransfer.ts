import { ref } from 'vue'
import type { Router } from 'vue-router'
import { buildProjectDetailLocation } from '@/router/navigation'
import { useAppStore } from '@/stores/app'

export interface AssistantSummaryDraftTransfer {
  projectId: number
  title: string
  text: string
  progress?: string
  risk?: string
  plans?: string
}

interface PendingAssistantSummaryTransfer {
  key: string
  owner: string
  draft: AssistantSummaryDraftTransfer
  timer: number
}

const TRANSFER_TTL_MS = 60_000
const HISTORY_STATE_KEY = 'assistantSummaryTransfer'

// Single-use in-memory transfer: browser history carries only a correlation ID, never draft text.
let pending: PendingAssistantSummaryTransfer | null = null
let seq = 0

export const assistantSummaryTransferTick = ref(0)

function nextTransferKey(): string {
  seq += 1
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID()
  }
  return `asst-sum-${Date.now().toString(36)}-${seq.toString(36)}`
}

function dropTransfer(key?: string) {
  if (!pending) return
  if (key !== undefined && pending.key !== key) return
  window.clearTimeout(pending.timer)
  pending = null
}

export function clearAssistantSummaryDraftTransfer() {
  dropTransfer()
}

export async function bringAssistantSummaryDraft(
  router: Router,
  draft: AssistantSummaryDraftTransfer
): Promise<boolean> {
  const owner = useAppStore().state.user?.id
  const projectId = Number(draft.projectId)
  const text = (draft.text || '').trim()
  if (!owner || !Number.isSafeInteger(projectId) || projectId <= 0 || !text) {
    return false
  }

  dropTransfer()
  const key = nextTransferKey()
  pending = {
    key,
    owner,
    draft: {
      projectId,
      title: (draft.title || '').trim(),
      text,
      ...(draft.progress?.trim() ? { progress: draft.progress.trim() } : {}),
      ...(draft.risk?.trim() ? { risk: draft.risk.trim() } : {}),
      ...(draft.plans?.trim() ? { plans: draft.plans.trim() } : {})
    },
    timer: window.setTimeout(() => dropTransfer(key), TRANSFER_TTL_MS)
  }

  const location = buildProjectDetailLocation(projectId, { tab: 'summaries' })
  const resolved = router.resolve(location)
  let delivered = false

  try {
    if (resolved.fullPath === router.currentRoute.value.fullPath) {
      if (typeof window !== 'undefined' && window.history?.replaceState) {
        const currentState =
          window.history.state && typeof window.history.state === 'object'
            ? window.history.state
            : {}
        window.history.replaceState({ ...currentState, [HISTORY_STATE_KEY]: key }, '')
      }
      delivered = window.history.state?.[HISTORY_STATE_KEY] === key
    } else {
      const failure = await router.push({ ...location, state: { [HISTORY_STATE_KEY]: key } })
      delivered = !failure && window.history.state?.[HISTORY_STATE_KEY] === key
    }

    if (delivered) {
      assistantSummaryTransferTick.value += 1
    }
    return delivered
  } finally {
    if (!delivered) dropTransfer(key)
  }
}

export function takeAssistantSummaryDraft(projectId: number): AssistantSummaryDraftTransfer | null {
  const transfer = pending
  if (!transfer || transfer.key !== window.history.state?.[HISTORY_STATE_KEY]) {
    return null
  }
  dropTransfer(transfer.key)
  if (
    transfer.owner !== useAppStore().state.user?.id ||
    transfer.draft.projectId !== Number(projectId)
  ) {
    return null
  }
  return { ...transfer.draft }
}
