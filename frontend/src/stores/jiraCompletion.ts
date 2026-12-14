import { shallowRef } from 'vue'
import { useAppStore } from './app'
import type { Project, Todo, TodoStatus } from '@/api/types'

type Confirmation = {
  title: string
  jiraKey: string
  resolve: (confirmed: boolean) => void
}

export const pendingCompletion = shallowRef<Confirmation | null>(null)

export function confirmLinkedCompletion(
  todo: Todo,
  nextStatus: TodoStatus | undefined,
  project: Pick<Project, 'id' | 'reporter' | 'followers'> | null | undefined
): Promise<boolean> {
  if (nextStatus !== 'done' || todo.status === 'done' || !todo.jira_key || todo.jira_gateway) return Promise.resolve(true)
  const store = useAppStore()
  if (!store.canEditTodoInProject(todo, project) || !store.canManageTodoJira(todo, project)) return Promise.resolve(true)
  if (pendingCompletion.value) return Promise.resolve(false)

  const jiraKey = todo.jira_key
  return new Promise(resolve => {
    pendingCompletion.value = { title: todo.title, jiraKey, resolve }
  })
}

export function finishCompletion(confirmed: boolean) {
  const active = pendingCompletion.value
  pendingCompletion.value = null
  active?.resolve(confirmed)
}
