import type { Domain } from './case'
import type { SandboxExecution } from './sandbox'

// Type definitions for Chat / Orchestrator

/** A chat agent that is not a business domain: no cases, no review, only conversations */
export type ChatAgent = 'science'

/**
 * What an access profile grants (GET /auth/me "domains"): the agent of a business domain or a chat
 * agent. Kept apart from `Domain`, which names the domains that have cases.
 */
export type AgentAccess = Domain | ChatAgent

export type LessonStatus = 'proposed' | 'validated' | 'rejected'

/** A lesson the science agent proposes after correcting itself; a person validates or rejects it */
export interface ProposedLesson {
  id: string
  title: string
  lesson: string
  evidence: string
  /** set once decided (a reloaded conversation); absent or "proposed" while waiting */
  status?: LessonStatus
  decided_by?: string | null
  decision_reason?: string | null
}

/** POST /lessons/{id}/validate | /reject: the lesson after the decision (backend/app/services/lessons.py) */
export interface LessonDecision extends ProposedLesson {
  status: LessonStatus
  proposed_by?: string | null
  session_id?: string | null
  created_at?: string | null
  decided_at?: string | null
}

export interface ChatSession {
  session_id: string
  id: string
  agent_id?: string
  status: string
  welcome_message?: string
  created_at?: string
  updated_at?: string
  last_message?: string
}

export interface SuggestedAction {
  label: string
  action: string
  params?: Record<string, any>
}

export interface ToolCallInfo {
  name: string
  status: string
  server_label?: string
  output?: string
  error?: string
}

export interface ToolDisplayMeta {
  label: Record<string, string>
  short: string
  category: string
}

export interface ToolDisplayConfig {
  tools: Record<string, ToolDisplayMeta>
  servers: Record<string, { label: string; color: string }>
  categories: Record<string, { label: Record<string, string>; icon: string }>
}

export interface TokenUsage {
  prompt_tokens: number
  completion_tokens: number
  total_tokens: number
}

export interface ChatMessage {
  id: string
  role: 'user' | 'assistant' | 'system'
  content: string
  agent_id?: string
  entity_id?: string
  entity_type?: string
  suggested_actions?: SuggestedAction[]
  tool_calls?: ToolCallInfo[]
  token_usage?: TokenUsage
  processing_time_ms?: number
  model_id?: string
  created_at?: string
  /** Trace of this assistant turn: live while streaming, rebuilt from saved_trace afterwards */
  trace?: TurnTrace
  /** Application trace saved with the message by the backend (turn_trace.TurnTrace) */
  saved_trace?: SavedTurnTrace | null
  /** True while the turn is streaming */
  streaming?: boolean
  /** Turn stopped by the user */
  stopped?: boolean
  /** Turn failed */
  error?: string
  /** Lessons the agent proposed in this turn, to validate or reject */
  lessons?: ProposedLesson[]
}

export interface ChatResponse {
  session_id: string
  intent: string
  agent_id?: string
  message: string
  suggested_actions: SuggestedAction[]
  entity_reference?: {
    type: string
    id: string
  }
  tool_calls?: ToolCallInfo[]
  token_usage?: TokenUsage
  model_id?: string
}

export interface PromptResponse {
  prompt: string
  is_custom: boolean
  agent_id?: string | null
  /** the MLflow prompt the agent profile runs (when not overridden) */
  name?: string
  version?: string | null
}

/** An agent profile the user may talk to (backend/app/agents.py) */
export interface AgentInfo {
  id: string
  domain: string
  name: string
  name_fr?: string
  description: string
  description_fr?: string
  color: string
  icon: string
  path: string
}

// ---------------------------------------------------------------------------
// SSE stream contract — POST /api/v1/chat/sessions/<id>/messages (backend/app/services/chat/turn.py)
// ---------------------------------------------------------------------------

export type RoutingMethod = 'semantic' | 'llm' | 'sticky' | 'keywords'

export interface RoutingEvent {
  type: 'routing'
  agent_id: string
  method: RoutingMethod
  score: number | null
  candidates: { agent_id: string; score: number }[]
  duration_ms: number
}

export interface A2AAgentCard {
  name: string
  description?: string
  version?: string
  url?: string
  skills?: string[]
}

export interface A2ARequestEvent {
  type: 'a2a'
  phase: 'request'
  method?: string
  agent: A2AAgentCard
  auth: { scheme: string; audience?: string | null }
  profile?: string
  mode?: string
  context_id?: string
  message_id?: string
}

export type A2ATaskState = 'submitted' | 'working' | 'completed' | 'failed' | 'rejected' | 'canceled' | string

export interface A2AStatusEvent {
  type: 'a2a'
  phase: 'status'
  state: A2ATaskState
  task_id?: string
  context_id?: string
  elapsed_ms?: number
}

export type GuardrailStatus = 'passed' | 'modified' | 'blocked' | 'skipped' | 'error' | string

export interface GuardrailsEvent {
  type: 'guardrails'
  stage: 'input' | 'output' | string
  status: GuardrailStatus
  rail?: string | null
}

/** The agent's tools the user's access profile does not allow (not offered to the model) */
export interface GovernanceEvent {
  type: 'governance'
  withheld_tools: string[]
}

export interface ToolEvent {
  type: 'tool_call' | 'tool_result'
  name: string
  server?: string
  status?: string
  /** tool_result: call arguments (JSON text) */
  arguments?: string
  /** tool_result of run_python: the OpenShell sandbox execution */
  sandbox?: SandboxExecution
  error?: string
}

export interface DoneA2ASummary {
  task_id?: string
  context_id?: string
  state?: string
  duration_ms?: number
  agent_duration_ms?: number
  caller?: string | null
  agent?: string
  status?: string
  prompt?: { name?: string; version?: string | number | null; source?: string }
  guardrails?: { input?: { status?: string; rail?: string | null }; output?: { status?: string; rail?: string | null } }
}

/** Link of a turn to its MLflow trace (backend, agent and tool spans) */
export interface TraceLink {
  mlflow_trace_id?: string | null
  mlflow_url?: string | null
}

/** Events of a turn as saved by the backend: each streamed event with its offset "t" (ms) */
export interface SavedTurnTrace extends TraceLink {
  events: (StreamEvent & { t: number })[]
  first_text_ms?: number | null
  duration_ms?: number
  done?: DoneEvent | null
}

export interface DoneEvent {
  type: 'done'
  trace?: TraceLink
  response_id?: string | null
  usage?: TokenUsage | null
  tool_calls?: ToolCallInfo[]
  agent_id?: string
  model_id?: string | null
  suggested_actions?: SuggestedAction[]
  a2a?: DoneA2ASummary | null
  /** lessons proposed during the turn (science agent; empty for the others) */
  lessons?: ProposedLesson[]
}

export type StreamEvent =
  | RoutingEvent
  | { type: 'agent_resolved'; agent_id: string }
  | A2ARequestEvent
  | A2AStatusEvent
  | GuardrailsEvent
  | GovernanceEvent
  | ToolEvent
  | { type: 'text_delta'; delta: string }
  | { type: 'text_replace'; text: string }
  | { type: 'heartbeat'; elapsed_ms: number }
  | DoneEvent
  | { type: 'error'; message: string }

/** One entry of the per-turn timeline shown in the A2A panel */
export type TraceStep =
  | { kind: 'routing'; at: number; event: RoutingEvent }
  | { kind: 'request'; at: number; event: A2ARequestEvent }
  | { kind: 'state'; at: number; state: A2ATaskState; elapsedMs?: number; taskId?: string }
  | { kind: 'guardrails'; at: number; event: GuardrailsEvent }
  | { kind: 'governance'; at: number; withheld: string[] }
  | {
      kind: 'tool'; at: number; name: string; server?: string; status: 'running' | 'completed' | 'error' | string; doneAt?: number
      arguments?: string; sandbox?: SandboxExecution; error?: string
    }

export interface TurnTrace {
  startedAt: number
  /** ms since start of the first streamed text */
  firstTextAt?: number
  lastHeartbeatMs?: number
  agentId?: string
  routing?: RoutingEvent
  request?: A2ARequestEvent
  taskId?: string
  contextId?: string
  state?: A2ATaskState
  steps: TraceStep[]
  summary?: DoneA2ASummary | null
  modelId?: string | null
  usage?: TokenUsage | null
  finishedAt?: number
  /** The same turn in MLflow */
  mlflowTraceId?: string | null
  mlflowUrl?: string | null
}
