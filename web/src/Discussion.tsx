import { useMutation } from "@tanstack/react-query"
import { ArrowUp, Check, ChevronRight, FileText, Plus, Quote, RefreshCw, RotateCw, X } from "lucide-react"
import { type ReactNode, useRef, useState } from "react"
import { api, refresh } from "./api"
import { Flow } from "./Conversation"
import type { Agent, Dispatch, Note, Reply, Topic, TopicInfo } from "./contract"
import { ContextDialog } from "./Dialogs"
import { Prose, Timeline } from "./Transcript"
import { AgentIcon, CopyButton, modeOf, nameOf, timeOf } from "./ui"

const phases: Record<Dispatch["status"], string> = {
  collecting: "收集中",
  pending: "待发送",
  sending: "正在发送",
  queued: "已排队",
  running: "正在综合",
  completed: "已综合",
  failed: "综合未完成",
  unknown: "待核对",
  superseded: "需求已更新",
  empty: "未收到回复",
}

export function topicState(info: TopicInfo) {
  if (info.error) return "同步异常"
  if (info.binding !== "ready") return "正在建聊"
  return phases[info.state]
}

export type TopicDraft = {
  id: string
  question: string
  context: string
  title: string
  members: string[]
  to: string
}

function Audience({
  agents,
  selected,
  toggle,
}: {
  agents: Agent[]
  selected: string[]
  toggle: (member: string) => void
}) {
  return (
    <div className="welcome">
      <Flow />
      <h1>发起实时讨论</h1>
      <p>助手分别回答，原文实时显示在这里。Codex 在新聊天里综合一次。</p>
      <div className="choices">
        {agents.map((agent) => {
          const active = selected.includes(agent.name)
          return (
            <button
              type="button"
              key={agent.name}
              className="choice"
              aria-pressed={active}
              onClick={() => toggle(agent.name)}
            >
              <span className="choice-icon">
                <AgentIcon agent={agent.name} size={23} />
              </span>
              <span className="choice-text">
                <b>{nameOf(agent.name)}</b>
                <small>{modeOf(agent)}</small>
              </span>
              <span className="radio-check">{active && <Check size={11} />}</span>
            </button>
          )
        })}
      </div>
    </div>
  )
}

function Question({
  text,
  context,
  label,
  when,
}: {
  text: string
  context?: string
  label: string
  when: number
}) {
  return (
    <div className="question-block">
      <div className="meta">
        <span>{label}</span>
        <time>{timeOf.format(when)}</time>
      </div>
      <div className="question">
        {text}
        {context && (
          <details className="attached">
            <summary>
              <FileText size={14} />
              已附上下文 · {context.length} 字<ChevronRight size={14} />
            </summary>
            <div>{context}</div>
          </details>
        )}
      </div>
    </div>
  )
}

type QuoteText = (agent: string, text: string) => void
function Response({
  agent,
  title,
  when,
  text,
  quote,
  reply,
  children,
}: {
  agent: string
  title: string
  when: number
  text: string
  quote: QuoteText
  reply?: Reply
  children?: ReactNode
}) {
  const working = reply?.status === "running"
  return (
    <article className="answer">
      <div className="answer-head">
        <span className="agent-avatar">
          <AgentIcon agent={agent} size={17} />
        </span>
        <h3>{title}</h3>
        <time>{timeOf.format(when)}</time>
        {working && (
          <span className="working" role="status">
            <span className="spinner" />
            正在回复
          </span>
        )}
        {reply?.status === "waiting" && <small>等待上一条回复</small>}
      </div>
      {working && text ? (
        <div className="preview">{text}</div>
      ) : (
        text && (
          <>
            <Prose text={text} />
            <div className="reply-actions">
              <CopyButton text={text} />
              <button
                type="button"
                className="quiet small"
                onMouseDown={(event) => event.preventDefault()}
                onClick={(event) => {
                  const selection = window.getSelection()
                  const body = event.currentTarget.closest("article")?.querySelector(".prose")
                  const excerpt =
                    selection?.rangeCount === 1 &&
                    body?.contains(selection.getRangeAt(0).commonAncestorContainer)
                      ? selection.toString().trim()
                      : ""
                  quote(agent, excerpt || text)
                }}
              >
                <Quote size={14} />
                引用
              </button>
              {reply && (
                <span className="local-result">
                  {
                    {
                      pending: "等待同步",
                      injecting: "正在写入上下文",
                      injected: "已写入 Codex 上下文",
                      failed: "写入失败",
                      unknown: "写入待核对",
                      skipped: "仅存档",
                    }[reply.sync]
                  }
                </span>
              )}
            </div>
          </>
        )
      )}
      {children}
    </article>
  )
}

function ThreadLog({
  topic,
  quote,
  retry,
}: {
  topic: Topic
  quote: QuoteText
  retry: (request: Note, agent: string) => void
}) {
  const events: { time: number; key: string; body: ReactNode }[] = []
  const jobs = new Map<string, "summary" | "post">()
  const add = (time: number, key: string, body: ReactNode) => events.push({ time, key, body })
  for (const [index, round] of topic.rounds.entries()) {
    jobs.set(round.summary.id, "summary")
    for (const post of round.posts) {
      const note = post.request
      const target = note.to === "all" ? "全体助手" : nameOf(note.to)
      if (post.dispatch) jobs.set(post.dispatch.id, "post")
      add(
        post.created_at,
        note.id,
        <>
          {note.to === "all" && (
            <div className="round-title">
              第 {index + 1} 轮 · {phases[round.summary.status]}
            </div>
          )}
          <Question
            text={note.question}
            context={note.context}
            when={post.created_at}
            label={`${note.source_thread ? "Codex" : "Web"} · 发给 ${target}`}
          />
          {post.dispatch && post.dispatch.status !== "completed" && (
            <p className="delivery-note">
              {post.dispatch.error ??
                (post.dispatch.status === "running" ? "Codex 正在回复" : phases[post.dispatch.status])}
            </p>
          )}
        </>,
      )
      for (const reply of post.replies) {
        add(
          reply.updated_at,
          reply.id,
          <Response
            agent={reply.agent}
            title={nameOf(reply.agent)}
            reply={reply}
            when={reply.updated_at}
            text={reply.text}
            quote={quote}
          >
            {reply.status === "cancelled" && <small>已结束旧需求，回复不再参与综合</small>}
            {reply.status === "failed" && (
              <div className="interrupted">
                {reply.error}
                {index === topic.rounds.length - 1 && (
                  <button type="button" className="quiet" onClick={() => retry(note, reply.agent)}>
                    <RefreshCw size={14} />
                    重新提问
                  </button>
                )}
              </div>
            )}
          </Response>,
        )
      }
    }
  }
  for (const turn of topic.dialogue) {
    const job = turn.client_id ? jobs.get(turn.client_id) : undefined
    if (!job && turn.question) {
      add(
        turn.created_at,
        `native-${turn.id}`,
        <Question text={turn.question} when={turn.created_at} label="来自 Codex 聊天" />,
      )
    }
    if (turn.answer) {
      const stamp = turn.completed_at ?? turn.created_at
      add(
        stamp,
        turn.id,
        <Response
          agent="codex"
          title={job === "summary" ? "Codex 综合" : "Codex"}
          text={turn.answer}
          when={stamp}
          quote={quote}
        />,
      )
    } else if (!job && turn.question) {
      add(
        turn.created_at,
        turn.id,
        <div className="working">{turn.status === "running" ? "Codex 正在回复…" : "本次回复已结束"}</div>,
      )
    }
  }
  return (
    <Timeline>
      {events
        .sort((a, b) => a.time - b.time)
        .map((item) => (
          <div className="discussion-event" key={item.key}>
            {item.body}
          </div>
        ))}
    </Timeline>
  )
}

function Progress({ topic }: { topic: Topic }) {
  const round = topic.rounds.at(-1)
  const replies = round?.posts.flatMap((post) => post.replies) ?? []
  const done = replies.filter((reply) => reply.status === "completed").length
  const missed = replies.filter((reply) => reply.status === "failed" || reply.status === "cancelled").length
  return (
    <div className="discussion-progress">
      <div className="column">
        <div className="member-list">
          {topic.info.members.map((agent) => (
            <span key={agent}>
              <AgentIcon agent={agent} size={15} />
              {nameOf(agent)}
            </span>
          ))}
        </div>
        <div className="progress-note" role="status">
          <span>
            {done}/{replies.length} 已回复{missed > 0 && ` · ${missed} 缺席`}
          </span>
          {!topic.info.error && ["collecting", "sending", "running", "queued"].includes(topic.info.state) && (
            <span className="spinner" />
          )}
          <span>{topicState(topic.info)}</span>
        </div>
      </div>
    </div>
  )
}

export function Discussion({
  topic,
  agents,
  offline,
  drafts,
  openTopic,
}: {
  topic?: Topic
  agents: Agent[]
  offline: boolean
  drafts: Map<string, TopicDraft>
  openTopic: (key: string) => void
}) {
  const available = agents.filter((agent) => agent.name !== "codex" && agent.name !== "all")
  const key = topic?.info.id ?? ""
  const [draft, setDraft] = useState<TopicDraft>(
    () =>
      drafts.get(key) ?? {
        id: crypto.randomUUID(),
        question: "",
        context: "",
        title: "",
        to: "codex",
        members: topic?.info.members ?? available.slice(0, 2).map((agent) => agent.name),
      },
  )
  const [editing, setEditing] = useState<string | null>(null)
  const input = useRef<HTMLTextAreaElement>(null)
  const update = (changes: Partial<TopicDraft>) => {
    const next = { ...draft, ...changes, id: crypto.randomUUID() }
    setDraft(next)
    drafts.set(key, next)
  }
  const send = useMutation({
    mutationFn: (data: TopicDraft) => {
      const fields = { id: data.id, question: data.question.trim(), context: data.context }
      return topic
        ? api.post(key, { ...fields, to: data.to, epoch: topic.rounds.length })
        : api.discuss({ ...fields, members: data.members, title: data.title.trim() || null })
    },
    onSuccess: (result, sent) => {
      if (sent.id === draft.id) {
        drafts.delete(key)
        setDraft({
          ...draft,
          question: "",
          context: "",
          id: crypto.randomUUID(),
          to: draft.to === "all" ? "codex" : draft.to,
        })
      }
      refresh()
      if (!topic) openTopic(result.info.id)
      else input.current?.focus()
    },
  })
  const sync = useMutation({ mutationFn: api.retryTopic, onSuccess: refresh })
  const tooLong = draft.question.length + draft.context.length > 15000
  const enough = draft.members.length >= 2 && draft.members.length <= 6
  const unresolved = topic && /^@[\w.-]+(?:\s|$)/.test(draft.question)
  const ready = !offline && !send.isPending && draft.question.trim() && !tooLong && enough && !unresolved
  const revise = Boolean(topic && draft.to === "all")
  const error =
    send.error?.message ??
    sync.error?.message ??
    topic?.info.error ??
    topic?.sync_error ??
    topic?.rounds.at(-1)?.summary.error
  function quote(agent: string, text: string) {
    setEditing(`引用 ${nameOf(agent)} 的回复\n${text}`)
  }
  function retry(request: Note, agent: string) {
    update({ question: request.question, context: request.context ?? "", to: agent })
    input.current?.focus()
  }
  function submit() {
    if (ready) send.mutate(draft)
  }
  if (!topic && available.length < 2)
    return (
      <div className="unconfigured">
        <h1>讨论需要至少两位助手</h1>
        <p>在 config.yaml 中启用 Claude 和 agy 后重启本机服务。</p>
        <button
          type="button"
          className="secondary"
          onClick={() => {
            location.hash = "new"
          }}
        >
          使用单人会话
        </button>
      </div>
    )
  return (
    <div className={topic ? "conversation discussion" : "conversation discussion blank"}>
      {topic && (
        <>
          <Progress topic={topic} />
          {topic.waiting && (
            <p className="sync-wait" role="status">
              {topic.waiting}
            </p>
          )}
          <ThreadLog topic={topic} quote={quote} retry={retry} />
        </>
      )}
      <div className="column compose-area">
        {!topic && (
          <Audience
            agents={available}
            selected={draft.members}
            toggle={(name) =>
              update({
                members: draft.members.includes(name)
                  ? draft.members.filter((n) => n !== name)
                  : [...draft.members, name],
              })
            }
          />
        )}
        {error && (
          <div className="notice" role="alert">
            {error}
            {topic?.info.error && topic.info.binding !== "unknown" && (
              <button
                type="button"
                className="quiet"
                disabled={offline || sync.isPending}
                onClick={() => sync.mutate(key)}
              >
                重新核对
              </button>
            )}
            {(send.error || sync.error) && (
              <button
                type="button"
                className="icon"
                aria-label="关闭提示"
                onClick={() => {
                  send.reset()
                  sync.reset()
                }}
              >
                <X size={15} />
              </button>
            )}
          </div>
        )}
        {topic && (
          <fieldset className="recipients" aria-label="发送给" disabled={send.isPending}>
            {["codex", ...draft.members, "all"].map((member) => (
              <button
                key={member}
                type="button"
                className="quiet"
                aria-pressed={draft.to === member}
                onClick={() => {
                  update({ to: member })
                  input.current?.focus()
                }}
              >
                {member === "all" ? (
                  <>
                    <RotateCw size={14} />
                    新一轮
                  </>
                ) : (
                  <>
                    <AgentIcon agent={member} size={15} />
                    {nameOf(member)}
                  </>
                )}
              </button>
            ))}
          </fieldset>
        )}
        <div className="composer">
          {!topic && (
            <input
              className="topic-title"
              maxLength={100}
              aria-label="讨论标题"
              placeholder="讨论标题（选填）"
              value={draft.title}
              onChange={(e) => update({ title: e.target.value })}
            />
          )}
          {draft.context && (
            <div className="context-chip">
              <button type="button" className="quiet" onClick={() => setEditing(draft.context)}>
                <FileText size={14} />
                上下文 · {draft.context.length} 字
              </button>
              <button
                type="button"
                className="icon"
                onClick={() => update({ context: "" })}
                aria-label="移除上下文"
              >
                <X size={14} />
              </button>
            </div>
          )}
          <textarea
            ref={input}
            rows={topic ? 2 : 3}
            maxLength={8000}
            value={draft.question}
            aria-label="讨论消息"
            disabled={send.isPending}
            onChange={(e) => {
              const text = e.target.value
              const mention = topic ? /^@([\w.-]+)\s/i.exec(text) : null
              const member =
                mention &&
                ["codex", ...draft.members].find((n) => n.toLowerCase() === mention[1]?.toLowerCase())
              update(
                member && mention
                  ? { to: member, question: text.slice(mention[0].length) }
                  : { question: text },
              )
            }}
            onKeyDown={(e) => {
              if (
                e.key === "Enter" &&
                !e.shiftKey &&
                !e.nativeEvent.isComposing &&
                e.nativeEvent.keyCode !== 229
              ) {
                e.preventDefault()
                submit()
              }
            }}
            placeholder={
              !topic
                ? "描述需要一起评审的问题…"
                : revise
                  ? "写下新需求，发给所有助手…"
                  : `向 ${nameOf(draft.to)} 提问，或输入 @ 切换助手…`
            }
          />
          <div className="actions">
            <button type="button" className="quiet" onClick={() => setEditing(draft.context)}>
              <Plus size={16} />
              {draft.context ? "编辑上下文" : "补充上下文"}
            </button>
            <button type="button" className="primary discuss-send" disabled={!ready} onClick={submit}>
              {send.isPending ? <span className="spinner" /> : <ArrowUp size={16} />}
              {!topic ? "发起讨论" : revise ? "开始新一轮" : `发送给 ${nameOf(draft.to)}`}
            </button>
          </div>
        </div>
        <div className="footnote">
          <span className={tooLong || !enough || unresolved ? "danger" : undefined}>
            {tooLong
              ? "问题和上下文合计不能超过 15,000 字"
              : !enough
                ? "请选择 2 至 6 位助手"
                : unresolved
                  ? "请在 @ 后输入本轮成员名并加空格，或移除 @ 直接选人"
                  : !topic
                    ? "仅共享问题和所附上下文，绑定聊天中的问答将同步到这里"
                    : revise
                      ? "结束上一轮，将新需求发给全体助手，沿用绑定聊天"
                      : draft.to === "codex"
                        ? "只与 Codex 对话，不转发给其他助手"
                        : `仅发给 ${nameOf(draft.to)}，回复将静默写入 Codex`}
          </span>
          <span className="keys">Enter 发送 · Shift + Enter 换行</span>
        </div>
      </div>
      {editing !== null && (
        <ContextDialog
          initial={editing}
          limit={Math.min(8000, 15000 - draft.question.length)}
          save={(value) => {
            update({ context: value })
            setEditing(null)
            input.current?.focus()
          }}
          close={() => setEditing(null)}
        />
      )}
    </div>
  )
}
