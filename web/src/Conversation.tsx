import { useMutation } from "@tanstack/react-query"
import { ArrowLeftRight, ArrowUp, Check, ChevronDown, FileText, Plus, Square, X } from "lucide-react"
import { type KeyboardEvent, useRef, useState } from "react"
import { api, refresh } from "./api"
import type { Agent, Ask, Exchange, Session } from "./contract"
import { ContextDialog, defaultRoute, type Route, RouteDialog } from "./Dialogs"
import { Transcript } from "./Transcript"
import { AgentIcon, modeOf, nameOf } from "./ui"

export function Flow() {
  return (
    <svg viewBox="0 0 240 68" fill="none" className="flow" aria-hidden="true">
      <defs>
        <linearGradient id="flow-ink">
          <stop stopColor="currentColor" stopOpacity="0" />
          <stop offset=".32" stopColor="currentColor" />
          <stop offset=".68" stopColor="currentColor" />
          <stop offset="1" stopColor="currentColor" stopOpacity="0" />
        </linearGradient>
      </defs>
      {Array.from({ length: 13 }, (_, i) => i - 6).map((n) => (
        <path
          key={n}
          stroke="url(#flow-ink)"
          strokeWidth=".85"
          d={`M0 ${34 + 3 * n} C54 ${34 + 3 * n},66 ${2 + 4 * n},104 ${26 + 1.5 * n} S158 ${60 - 2 * n},185 ${47 - 2.5 * n} Q207 ${34 - 3 * n} 240 ${34 - 3 * n}`}
        />
      ))}
      <path className="flow-route" strokeWidth="1.45" d="M54 23 C73 16 84 14 104 26 S152 60 183 48" />
      <circle className="flow-point" cx="54" cy="23" r="3.8" />
      <circle className="flow-point" cx="183" cy="48" r="3.8" />
    </svg>
  )
}

function Picker({
  agents,
  selected,
  choose,
}: {
  agents: Agent[]
  selected: string
  choose: (name: string) => void
}) {
  const ordered = [...agents].sort((a, b) => Number(a.name === "codex") - Number(b.name === "codex"))
  return (
    <div className="welcome">
      <Flow />
      <h1>选择协作助手</h1>
      <p>选取相关上下文，让助手给出方案，再将回复带回 Codex。</p>
      <div className="choices">
        {ordered.map((agent) => (
          <button
            type="button"
            key={agent.name}
            className="choice"
            aria-pressed={agent.name === selected}
            onClick={() => choose(agent.name)}
          >
            <span className="choice-icon">
              <AgentIcon agent={agent.name} size={23} />
            </span>
            <span className="choice-text">
              <b>{nameOf(agent.name)}</b>
              <small>{modeOf(agent)}</small>
            </span>
            <span className="radio-check">
              {agent.name === selected && <Check size={11} strokeWidth={3} />}
            </span>
          </button>
        ))}
      </div>
    </div>
  )
}

export type Draft = { question: string; context: string; route: Route; agent: string; requestId: string }

export function Conversation({
  session,
  agents,
  offline,
  drafts,
  openSession,
}: {
  session?: Session
  agents: Agent[]
  offline: boolean
  drafts: Map<string, Draft>
  openSession: (key: string) => void
}) {
  const info = session?.info
  const key = info?.id ?? ""
  const [draft, setDraft] = useState<Draft>(
    () =>
      drafts.get(key) ?? {
        question: "",
        context: "",
        route: defaultRoute(info?.origin),
        agent: info?.agent ?? agents.find((a) => a.name === "claude")?.name ?? agents[0]?.name ?? "",
        requestId: crypto.randomUUID(),
      },
  )
  const [dialog, setDialog] = useState<"context" | "route" | Exchange | null>(null)
  const input = useRef<HTMLTextAreaElement>(null)
  const { question, context, agent, route } = draft
  const latest = session?.turns.at(-1)
  const hasProject = session?.turns.some((turn) => turn.request.project)
  const running = latest?.status === "running"
  const disabled = !agents.some((a) => a.name === agent)
  const update = (changes: Partial<Draft>) => {
    const next = { ...draft, requestId: crypto.randomUUID(), ...changes }
    drafts.set(key, next)
    setDraft(next)
  }
  const submit = useMutation({
    mutationFn: api.ask,
    onSuccess: (turn, ask) => {
      refresh()
      if (ask.id === draft.requestId) {
        const next = {
          ...draft,
          question: "",
          context: "",
          requestId: crypto.randomUUID(),
          route: route.id === "new" ? defaultRoute(info?.origin) : route,
        }
        drafts.delete(key)
        drafts.set(turn.session_id, next)
        setDraft(next)
      }
      if (!key) openSession(turn.session_id)
    },
  })
  const cancel = useMutation({ mutationFn: api.cancel, onSuccess: () => refresh() })
  const transfer = useMutation({
    mutationFn: ({ turn, target }: { turn: Exchange; target: string }) =>
      api.deliver(turn.request.id, { id: crypto.randomUUID(), target }),
    onSuccess: () => refresh(),
  })
  const busy = offline || running || submit.isPending
  const tooLong = question.length + context.length > 15000
  const canSubmit = Boolean(question.trim()) && !tooLong && !busy && !disabled
  const error = submit.error ?? cancel.error ?? transfer.error
  const dismiss = () => {
    submit.reset()
    cancel.reset()
    transfer.reset()
  }
  function send() {
    if (!canSubmit) return
    const ask: Ask = {
      id: draft.requestId,
      agent,
      question: question.trim(),
      context,
      session_id: info?.id,
      target: route.id,
    }
    submit.mutate(ask)
  }
  function retry(turn: Exchange) {
    submit.mutate({
      id: crypto.randomUUID(),
      agent,
      session_id: key,
      question: turn.request.question,
      context: turn.request.context,
      target: turn.destination === "inline" ? route.id : turn.destination,
    })
  }
  function onKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (
      event.key === "Enter" &&
      !event.shiftKey &&
      !event.nativeEvent.isComposing &&
      event.nativeEvent.keyCode !== 229
    ) {
      event.preventDefault()
      send()
    }
  }
  function close() {
    setDialog(null)
  }
  return (
    <div className={session ? "conversation" : "conversation blank"}>
      {session && (
        <Transcript turns={session.turns} retry={retry} deliver={setDialog} busy={busy || disabled} />
      )}
      <div className="column compose-area">
        {!session && <Picker agents={agents} selected={agent} choose={(name) => update({ agent: name })} />}
        {error && (
          <div className="notice" role="alert">
            {error.message}
            <button type="button" className="icon" aria-label="关闭提示" onClick={dismiss}>
              <X size={16} />
            </button>
          </div>
        )}
        {disabled && (
          <p className="notice" role="alert">
            此助手未启用。请检查配置或新建会话。
          </p>
        )}
        <div className="composer">
          {context && (
            <div className="context-chip">
              <button
                type="button"
                className="quiet"
                onClick={() => setDialog("context")}
                disabled={submit.isPending}
              >
                <FileText size={15} />
                上下文 · {context.length} 字
              </button>
              <button
                type="button"
                className="icon"
                aria-label="移除上下文"
                disabled={submit.isPending}
                onClick={() => update({ context: "" })}
              >
                <X size={14} />
              </button>
            </div>
          )}
          <textarea
            ref={input}
            value={question}
            rows={session ? 2 : 3}
            aria-label="输入问题"
            maxLength={8000}
            onKeyDown={onKeyDown}
            disabled={disabled || submit.isPending}
            onChange={(e) => update({ question: e.target.value })}
            placeholder={
              hasProject
                ? "在临时目录中追问。要继续操作项目，请回到 Codex。"
                : session
                  ? `继续向 ${nameOf(agent)} 提问…`
                  : `向 ${nameOf(agent)} 提问，或描述你想解决的问题…`
            }
          />
          <div className="actions">
            <button
              type="button"
              className="quiet"
              onClick={() => setDialog("context")}
              disabled={submit.isPending}
            >
              {context ? <FileText size={16} /> : <Plus size={17} />}
              {context ? "编辑上下文" : "补充上下文"}
            </button>
            <span className="sep" />
            <button
              type="button"
              className="quiet route-button"
              disabled={offline || submit.isPending}
              aria-label={`回传位置，${route.title}`}
              title={`回传位置 · ${route.title}`}
              onClick={() => setDialog("route")}
            >
              <ArrowLeftRight size={16} />
              <span>{route.title}</span>
              <ChevronDown size={14} />
            </button>
            {running && latest ? (
              <button
                className="submit"
                type="button"
                aria-label="停止回复"
                title="停止回复"
                onClick={() => cancel.mutate(latest.request.id)}
                disabled={offline || cancel.isPending}
              >
                <Square size={14} fill="currentColor" />
              </button>
            ) : (
              <button
                className="submit"
                type="button"
                aria-label="发送问题"
                title="发送问题"
                onClick={send}
                disabled={!canSubmit}
              >
                {submit.isPending ? <span className="spinner" /> : <ArrowUp size={19} strokeWidth={2.4} />}
              </button>
            )}
          </div>
        </div>
        <div className="footnote">
          {tooLong ? (
            <span role="alert" className="danger">
              问题和上下文合计不能超过 15,000 字
            </span>
          ) : (
            <>
              <span>
                {question.length >= 7000
                  ? `${question.length} / 8000`
                  : session
                    ? `${nameOf(agent)} · ${session.info.count} 轮对话`
                    : "仅发送问题和所附上下文"}
              </span>
              <span className="keys">
                Enter 发送<span>·</span>Shift + Enter 换行
              </span>
            </>
          )}
        </div>
      </div>
      {dialog === "context" && (
        <ContextDialog
          initial={context}
          limit={Math.min(8000, 15000 - question.length)}
          close={close}
          save={(value) => {
            update({ context: value })
            close()
            input.current?.focus()
          }}
        />
      )}
      {!offline && dialog === "route" && (
        <RouteDialog
          origin={info?.origin}
          current={route}
          close={close}
          select={(chosen) => {
            update({ route: chosen })
            close()
          }}
        />
      )}
      {!offline && dialog && typeof dialog === "object" && (
        <RouteDialog
          exchange={dialog}
          origin={info?.origin}
          current={defaultRoute(info?.origin)}
          close={close}
          select={(chosen) => {
            transfer.mutate({ turn: dialog, target: chosen.id })
            close()
          }}
        />
      )}
    </div>
  )
}
