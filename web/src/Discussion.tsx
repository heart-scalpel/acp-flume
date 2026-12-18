import { useMutation } from "@tanstack/react-query"
import {
  ArrowUp,
  BookOpen,
  Check,
  ChevronRight,
  FileText,
  Pause,
  Play,
  Plus,
  Quote,
  RefreshCw,
  RotateCw,
  X,
} from "lucide-react"
import { type ReactNode, useMemo, useRef, useState } from "react"
import { api, refresh } from "./api"
import { Flow } from "./Conversation"
import type { Agent, Dispatch, HostCommand, Note, Post, Reply, Topic, TopicInfo } from "./contract"
import { ContextDialog } from "./Dialogs"
import { type Anchor, parsePoints, plain } from "./points"
import { type Brief, type Source, usePublishBrief } from "./Reader"
import { ReadingDetails } from "./ReadingDetails"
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
  if (info.preparation === "paused") return "主持已暂停"
  if (info.preparation === "ready") return "等待 Codex"
  if (info.state === "queued") return "综合已排队"
  return phases[info.state]
}

export function topicBusy(info: TopicInfo) {
  return !info.error && !info.preparation && ["collecting", "sending", "running"].includes(info.state)
}

export type TopicDraft = {
  id: string
  question: string
  context: string
  title: string
  members: string[]
  to: string
  change: boolean
  hosted: boolean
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
      <p>选中的助手分别回答，Codex 在绑定聊天里综合一次。讨论内容对全体成员可见。</p>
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
  text,
  quote,
  reply,
  queued,
  evidence,
  children,
  ...source
}: Source & {
  agent: string
  anchors?: Anchor[]
  title: string
  text: string
  quote: QuoteText
  reply?: Reply
  queued?: boolean
  evidence?: ReactNode
  children?: ReactNode
}) {
  const working = reply?.status === "running"
  return (
    <article className="answer" data-answer={source.id}>
      <div className="answer-head">
        <span className="agent-avatar">
          <AgentIcon agent={agent} size={17} />
        </span>
        <h3>{title}</h3>
        <time>{timeOf.format(source.when)}</time>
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
            <Prose text={text} {...source} />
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
                      pending: queued ? "已排队，等待 Codex 接收" : "等待同步",
                      injecting: "正在写入上下文",
                      injected: "已写入 Codex 上下文",
                      attached: "已随消息送达 Codex",
                      failed: "写入失败",
                      unknown: "写入待核对",
                      skipped: "仅存档",
                    }[reply.sync]
                  }
                </span>
              )}
              {evidence}
            </div>
          </>
        )
      )}
      {children}
    </article>
  )
}

type Turn = Topic["dialogue"][number]

// Read the latest synthesis and check every citation against the public
// record. A quote that no reply contains is reported, never highlighted.
function briefOf(topic: Topic): { brief: Brief; anchors: Map<string, Anchor[]> } {
  const anchors = new Map<string, Anchor[]>()
  const current = topic.rounds.at(-1)
  const pending = !!current && ["sending", "queued", "running"].includes(current.summary.status)
  const automatic = new Set(
    topic.rounds.flatMap((round) => [
      round.summary.id,
      ...round.posts.flatMap((post) => (post.stage && post.dispatch ? [post.dispatch.id] : [])),
    ]),
  )
  let found: { turn: Turn; round: number } | undefined
  for (const [index, round] of topic.rounds.entries()) {
    const turn = topic.dialogue.find(
      (t) => t.client_id === round.summary.id && t.status === "completed" && t.answer,
    )
    if (turn) found = { turn, round: index + 1 }
  }
  if (!found) return { brief: { pending, findings: null }, anchors }
  const { turn, round } = found
  const when = turn.completed_at ?? turn.created_at
  const latest = (rounds: Topic["rounds"]) =>
    rounds
      .flatMap((r) => r.posts.flatMap((post) => post.replies))
      // A citation refers to what the host read, not to a later reply that repeats it.
      .filter((reply) => reply.status === "completed" && reply.updated_at <= when)
      .sort((a, b) => b.updated_at - a.updated_at)
  const own = topic.rounds[round - 1]
  const replies = [...latest(own ? [own] : []), ...latest(topic.rounds)]
  const findings =
    parsePoints(turn.answer)?.map((point, i) => ({
      key: `p${i}`,
      status: point.status,
      claim: point.claim,
      citations: point.citations.map((citation, j) => {
        const key = `q${i}-${j}`
        const target = plain(citation.quote)
        const reply = target
          ? replies.find((r) => r.agent.toLowerCase() === citation.agent && plain(r.text).includes(target))
          : undefined
        if (reply) anchors.set(reply.id, [...(anchors.get(reply.id) ?? []), { key, quote: citation.quote }])
        return { key, agent: citation.agent, quote: citation.quote, answer: reply?.id }
      }),
    })) ?? null
  // Turn start times have second precision. The thread order is exact.
  const newer = topic.dialogue
    .slice(topic.dialogue.indexOf(turn) + 1)
    .findLast((t) => t.status === "completed" && t.answer && !automatic.has(t.client_id ?? ""))
  return {
    brief: {
      pending,
      summary: { id: turn.id, round, when },
      findings,
      newer: newer && { id: newer.id, when: newer.completed_at ?? newer.created_at },
    },
    anchors,
  }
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
  const [inspect, setInspect] = useState<Post | null>(null)
  const { brief, anchors } = useMemo(() => briefOf(topic), [topic])
  usePublishBrief(brief)
  const latestBrief = topic.rounds
    .flatMap((r) => r.posts)
    .findLast((p) => p.request.change || p.request.to === "all")
  const scope = latestBrief?.request.id
  const events: { time: number; key: string; body: ReactNode }[] = []
  const jobs = new Map<string, { kind: "summary" | "post" | "host"; round: number }>()
  const add = (time: number, key: string, body: ReactNode) => events.push({ time, key, body })
  for (const [index, round] of topic.rounds.entries()) {
    jobs.set(round.summary.id, { kind: "summary", round: index + 1 })
    const queued = new Set(
      [round.summary, ...round.posts.map((post) => post.dispatch)].flatMap((job) =>
        job?.status === "queued" ? (job.bundle?.replies ?? []) : [],
      ),
    )
    for (const post of round.posts) {
      const note = post.request
      const target = note.to === "all" || note.to === "reviewers" ? "全体助手" : nameOf(note.to)
      const label = note.to === "none" ? "仅发布" : `点名 ${target}`
      const source = post.stage ? `主持 · 互评 ${post.stage}/2` : note.source_thread ? "Codex" : "Web"
      const projectLabel = note.project ? " · 项目任务" : ""
      if (post.dispatch) jobs.set(post.dispatch.id, { kind: post.stage ? "host" : "post", round: index + 1 })
      add(
        post.created_at,
        note.id,
        <>
          {post === round.posts[0] && (
            <div className="round-title">
              第 {index + 1} 轮 ·{" "}
              {index === topic.rounds.length - 1 ? topicState(topic.info) : phases[round.summary.status]}
            </div>
          )}
          <Question
            text={note.question}
            context={note.context}
            when={post.created_at}
            label={`${source}${projectLabel} · ${label}${note.change ? " · 更新共同要求" : ""}`}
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
            id={reply.id}
            anchors={reply.status === "completed" ? anchors.get(reply.id) : undefined}
            title={nameOf(reply.agent)}
            reply={reply}
            queued={queued.has(reply.id)}
            evidence={
              post.reading &&
              reply.status === "completed" && (
                <button type="button" className="quiet small reading-link" onClick={() => setInspect(post)}>
                  <BookOpen size={13} aria-hidden="true" />
                  回答依据 · {post.reading.included.length} 条
                  {post.reading.omitted.length > 0 && (
                    <span className="danger">另 {post.reading.omitted.length} 条未附</span>
                  )}
                </button>
              )
            }
            when={reply.updated_at}
            text={reply.text}
            quote={quote}
          >
            {post.reading && reply.status === "completed" && post.reading.scope !== scope && (
              <small>依据此前的共同要求，后续已更新</small>
            )}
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
          id={turn.id}
          title={job?.kind === "summary" ? "Codex 综合" : job?.kind === "host" ? "Codex 主持" : "Codex"}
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
    <>
      <Timeline>
        {events
          .sort((a, b) => a.time - b.time)
          .map((item) => (
            <div className="discussion-event" key={item.key}>
              {item.body}
            </div>
          ))}
      </Timeline>
      {inspect && <ReadingDetails topic={topic} post={inspect} close={() => setInspect(null)} />}
    </>
  )
}

function Progress({
  topic,
  disabled,
  control,
}: {
  topic: Topic
  disabled: boolean
  control: (action: HostCommand["action"]) => void
}) {
  const round = topic.rounds.at(-1)
  const replies = round?.posts.flatMap((post) => post.replies) ?? []
  const done = replies.filter((reply) => reply.status === "completed").length
  const missed = replies.filter((reply) => reply.status === "failed" || reply.status === "cancelled").length
  const hosting = round?.host && round.summary.status === "collecting"
  const paused = round?.host?.paused
  const invited = round?.posts.filter((p) => p.stage && p.replies.length > 0).length ?? 0
  const canStart =
    round?.summary.status === "completed" || (!round?.host && round?.summary.status === "collecting")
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
        <div className="progress-note" role="status" aria-atomic="true">
          <span>
            {done}/{replies.length} 已回复{missed > 0 && ` · ${missed} 缺席`}
          </span>
          {topicBusy(topic.info) && <span className="spinner" />}
          <span>
            {hosting && !topic.info.error
              ? `${paused ? "主持已暂停" : "Codex 主持"} · 互评 ${invited}/2`
              : topicState(topic.info)}
          </span>
        </div>
        {(hosting || canStart) && (
          <button
            type="button"
            className="quiet host-control"
            disabled={disabled}
            onClick={() => control(hosting ? (paused ? "resume" : "pause") : "start")}
          >
            {hosting && !paused ? <Pause size={14} /> : <Play size={14} />}
            {hosting ? (paused ? "继续主持" : "暂停主持") : "请 Codex 主持两轮互评"}
          </button>
        )}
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
  const available = agents.filter((agent) => !["codex", "all", "none", "reviewers"].includes(agent.name))
  const key = topic?.info.id ?? ""
  const [draft, setDraft] = useState<TopicDraft>(
    () =>
      drafts.get(key) ?? {
        id: crypto.randomUUID(),
        question: "",
        context: "",
        title: "",
        to: "none",
        change: false,
        hosted: false,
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
        ? api.post(key, {
            ...fields,
            to: data.to,
            epoch: topic.rounds.length,
            change: data.change && data.to !== "all",
            hosted: data.to === "all" && data.hosted,
          })
        : api.discuss({
            ...fields,
            members: data.members,
            title: data.title.trim() || null,
            hosted: data.hosted,
          })
    },
    onSuccess: (result, sent) => {
      if (sent.id === draft.id) {
        drafts.delete(key)
        setDraft({
          ...draft,
          question: "",
          context: "",
          id: crypto.randomUUID(),
          to: "none",
          hosted: false,
          change: false,
        })
      }
      refresh()
      if (!topic) openTopic(result.info.id)
      else input.current?.focus()
    },
  })
  const host = useMutation({
    mutationFn: (command: HostCommand) => api.host(key, command),
    onSuccess: refresh,
  })
  const sync = useMutation({ mutationFn: api.retryTopic, onSuccess: refresh })
  const tooLong = draft.question.length + draft.context.length > 15000
  const enough = draft.members.length >= 2 && draft.members.length <= 6
  const unresolved = topic && /^@[\w.-]+(?:\s|$)/.test(draft.question)
  const ready = !offline && !send.isPending && draft.question.trim() && !tooLong && enough && !unresolved
  const revise = Boolean(topic && draft.to === "all")
  const error =
    host.error?.message ??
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
          <Progress
            topic={topic}
            disabled={offline || host.isPending || send.isPending}
            control={(action) => host.mutate({ id: crypto.randomUUID(), epoch: topic.rounds.length, action })}
          />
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
            {(send.error || sync.error || host.error) && (
              <button
                type="button"
                className="icon"
                aria-label="关闭提示"
                onClick={() => {
                  host.reset()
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
          <fieldset className="recipients" aria-label="点名回答" disabled={send.isPending}>
            {["none", "codex", ...draft.members, "reviewers", "all"].map((member) => (
              <button
                key={member}
                type="button"
                className="quiet"
                aria-pressed={draft.to === member}
                onClick={() => {
                  update({ to: member, hosted: false, change: member === "all" ? false : draft.change })
                  input.current?.focus()
                }}
              >
                {member === "none" ? (
                  "仅发布"
                ) : member === "reviewers" ? (
                  "全体助手"
                ) : member === "all" ? (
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
                (mention[1]?.toLowerCase() === "all"
                  ? "reviewers"
                  : ["codex", ...draft.members].find((n) => n.toLowerCase() === mention[1]?.toLowerCase()))
              update(
                member && mention
                  ? { to: member, hosted: false, question: text.slice(mention[0].length) }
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
                  : draft.to === "none"
                    ? "发布到讨论区，输入 @ 点名回答…"
                    : draft.to === "reviewers"
                      ? "向全体助手提问…"
                      : `向 ${nameOf(draft.to)} 提问…`
            }
          />
          <div className="actions">
            <button
              type="button"
              className="quiet context-button"
              aria-label={draft.context ? "编辑上下文" : "补充上下文"}
              onClick={() => setEditing(draft.context)}
            >
              <Plus size={16} />
              <span>{draft.context ? "编辑上下文" : "补充上下文"}</span>
            </button>
            {!topic || revise ? (
              <button
                type="button"
                className="quiet option-toggle"
                aria-pressed={draft.hosted}
                onClick={() => update({ hosted: !draft.hosted })}
              >
                <span className="radio-check">{draft.hosted && <Check size={11} />}</span>
                Codex 主持两轮互评
              </button>
            ) : (
              <button
                type="button"
                className="quiet option-toggle"
                aria-pressed={draft.change}
                onClick={() => update({ change: !draft.change })}
              >
                <span className="radio-check">{draft.change && <Check size={11} />}</span>
                更新共同要求
              </button>
            )}
            <button type="button" className="primary discuss-send" disabled={!ready} onClick={submit}>
              {send.isPending ? <span className="spinner" /> : <ArrowUp size={16} />}
              {!topic
                ? "发起讨论"
                : revise
                  ? "开始新一轮"
                  : draft.to === "none"
                    ? "发布"
                    : draft.to === "reviewers"
                      ? "邀请全体"
                      : `发送给 ${nameOf(draft.to)}`}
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
                    ? draft.hosted
                      ? "先独立回答，再互评两轮，最后综合一次。可随时暂停主持。"
                      : "讨论区和绑定聊天中的发言、附件与回复将共享给成员"
                    : revise
                      ? "结束上一轮，点名全体助手重新评审，沿用绑定聊天"
                      : draft.to === "none"
                        ? "全员可见 · 无人需要回答"
                        : draft.to === "reviewers"
                          ? "全员可见 · 所有评审助手回答，Codex 不自动综合"
                          : `全员可见 · 仅 ${nameOf(draft.to)} 回答`}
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
