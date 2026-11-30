export type User = { id: string; username: string; is_admin: boolean; desktop_storage?: 'local' | 'fallback' }
export type Engine = 'postgresql' | 'mysql' | 'mongodb'
export type TlsMode = 'auto' | 'verify' | 'local'
export type Role = 'reader' | 'requester' | 'approver'
export type Connection = {
  id: string
  name: string
  engine: Engine
  namespace: string
  objects: Record<string, string[]>
  include_all_objects: boolean
  tls_mode: TlsMode
  write_enabled: boolean
  roles: Role[]
}
export type Schema = Record<string, {
  fields: Record<string, { type: string; nullable: boolean }>
  primary_key: string[]
}>
export type Run = {
  id: string
  user_id: string
  connection_id: string
  question?: string
  operation: 'select' | 'insert' | 'update' | 'delete'
  status: string
  created_at: string
  expires_at: string | null
  generation_ms: number
  execution_ms: number | null
  row_count: number | null
  outcome_message: string | null
  plan_source: 'model' | 'cache' | 'saved' | 'manual' | 'edited'
  preview?: { statement: string; parameters: Record<string, unknown>; before?: Record<string, unknown> | null }
  rows?: Record<string, unknown>[]
  truncated?: boolean
}
export type ApprovalOverview = { incoming: Run[]; submitted: Run[]; reviewed: Run[] }
export type Metrics = {
  generated: number
  executed: number
  errors: number
  error_rate: number | null
  generation_p95_ms: number | null
  execution_p95_ms: number | null
  rows_returned: number
  cache_hits: number
  saved_query_hits: number
}
export type Audit = {
  id: string
  actor_id: string | null
  connection_id: string | null
  connection_name: string | null
  query_id: string | null
  action: string
  created_at: string
}
export type Grant = { user_id: string; role: Role }
export type ModelProvider = 'openai' | 'gemini' | 'ollama' | 'compatible'
export type ModelSelection = ModelProvider | 'environment'
export type ModelSettings = {
  active_provider: ModelSelection
  effective_provider: ModelProvider | 'demo' | null
  effective_model: string | null
  environment_openai_key: boolean
  environment_model: string
  profiles: Partial<Record<ModelProvider, { model: string; base_url: string; has_key: boolean }>>
}
export type QueryCacheSettings = { enabled: boolean; available: boolean; ttl_minutes: number }
export type SavedQuery = {
  id: string; name: string; aliases: string[]; plan: object; enabled: boolean; hit_count: number
}
export type QuerySuggestion = { question: string; count: number; plan: object }

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message)
  }
}

export async function api<T>(path: string, method = 'GET', body?: unknown, signal?: AbortSignal): Promise<T> {
  const response = await fetch('/api' + path, {
    method,
    signal,
    headers: {
      'X-Workspace-Request': 'web',
      ...(body === undefined ? {} : { 'Content-Type': 'application/json' }),
    },
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  if (response.status === 204) return undefined as T
  const data = await response.json().catch(() => null)
  if (!response.ok) {
    const detail = data?.detail
    const message = typeof detail === 'string'
      ? detail
      : Array.isArray(detail)
        ? detail.map((field) => field.message).join(' ')
        : 'The workspace could not complete this request.'
    throw new ApiError(response.status, message)
  }
  return data as T
}

export const engineNames: Record<Engine, string> = {
  postgresql: 'PostgreSQL', mysql: 'MySQL', mongodb: 'MongoDB',
}

export function errorMessage(error: unknown) {
  return error instanceof Error ? error.message : 'Something went wrong.'
}

export function when(value: string) {
  return new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short' }).format(new Date(value))
}

export function cell(value: unknown): string {
  if (value === null || value === undefined) return '—'
  return typeof value === 'object' ? JSON.stringify(value) : String(value)
}
