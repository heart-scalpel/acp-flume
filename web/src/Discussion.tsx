import { useState } from "react"
import type { ChatTurn, HostCommand, Note, Post, Reply, Round, Topic } from "./contract"
import { hostState, phases, type Timeline, topicBusy, topicState } from "./discussionState"
import Prose from "./Prose"
import { readable, statusLabels } from "./points"
import { useReading } from "./Reader"
import { ReadingDetails } from "./ReadingDetails"
import { Answer, CodexLink, Question, type Quote } from "./Transcript"
import { AgentIcon, age, Icon, nameOf, timeOf } from "./ui"

export function Progress({
  topic,
  disabled,
  control,
}: {
  topic: Topic
  disabled: boolean
  control: (action: HostCommand["action"]) => void
}) {
  const round = topic.rounds.at(-1)
  if (!round) return null
  const { hosting, paused, invited } = hostState(round)
  const replies = round.posts.flatMap((post) => post.replies)
  const done = replies.filter((r) => r.status === "completed").length
  const missed = replies.filter((r) => r.status === "failed" || r.status === "cancelled").length
  const active = topicBusy(topic.info)
  const ongoing = active || hosting || topic.waiting || round.summary.status !== "completed"
  if (!ongoing && !missed) return null
  const { binding, thread } = topic.info
  return (
    <div className="progress-note" role="status" aria-atomic="true">
      {active && <span className="spinner" />}
      <span>
        {hosting && !topic.info.error
          ? `${paused ? "主持已暂停" : "Codex 主持"} · 互评 ${invited}/2`
          : topicState(topic.info)}
      </span>
      <span>
        {done}/{replies.length} 已回复{missed > 0 && ` · ${missed} 缺席`}
      </span>
      {binding === "ready" && thread && <CodexLink id={thread.id} />}
      {hosting && (
        <button type="button" disabled={disabled} onClick={() => control(paused ? "resume" : "pause")}>
          <Icon name={paused ? "resume" : "pause"} size={15} />
          {paused ? "继续主持" : "暂停主持"}
        </button>
      )}
      {topic.waiting && <span className="sync-wait">{topic.waiting}</span>}
    </div>
  )
}

function syncLabel(reply: Reply, queued: boolean) {
  return {
    pending: queued ? "已排队，等待 Codex 接收" : "等待同步",
    injecting: "正在写入上下文",
    injected: "已写入 Codex 上下文",
    attached: "已随消息送达 Codex",
    failed: "写入失败",
    unknown: "写入待核对",
    skipped: "仅存档",
  }[reply.sync]
}

function Findings({
  summary,
  newer,
}: {
  summary: Timeline["summaries"][number]["summary"]
  newer?: ChatTurn
}) {
  const { active, follow } = useReading()
  const hasSources = summary.points.some((point) => point.citations.some((cite) => cite.answer))
  return (
    <>
      {!!summary.points.length && (
        <section className="points" aria-label="结论要点">
          <header className="points-heading">
            <h3>结论要点</h3>
            <span>{hasSources ? "点引文看原话 · 判断来自 Codex" : "Codex 归纳，暂无可定位的原话"}</span>
          </header>
          {summary.points.map((item) => (
            <div
              className="claim"
              key={item.key}
              data-point={item.key}
              data-status={item.status}
              data-located={active?.point === item.key ? "" : undefined}
            >
              <p className="claim-title">
                <b>{statusLabels[item.status]}</b>
                {item.claim}
              </p>
              <ul className="sources">
                {item.citations.map(({ agent, quote, key, answer, number, reason, ambiguous }, i) => (
                  <li key={key}>
                    {reason && reason.label !== item.citations[i - 1]?.reason?.label && (
                      <p className="reason">
                        <span>{reason.label}</span>
                        {reason.text}
                      </p>
                    )}
                    {answer ? (
                      <button
                        type="button"
                        className="reference"
                        aria-pressed={active?.anchor?.key === key}
                        aria-label={`查看 ${nameOf(agent)} 的原话 ${number}`}
                        aria-description={reason && `${reason.label} · ${reason.text}`}
                        onClick={() =>
                          follow({ anchor: { key, quote }, answer, label: `${nameOf(agent)} 的原话` })
                        }
                      >
                        <AgentIcon agent={agent} size={15} />
                        <span className="source-name">{nameOf(agent)}</span>
                        <q>{readable(quote)}</q>
                        <Icon name="right" size={14} />
                      </button>
                    ) : (
                      <div className="unmatched">
                        <AgentIcon agent={agent} size={15} />
                        <span className="source-name">{nameOf(agent)}</span>
                        <q>{readable(quote)}</q>
                        <small>{ambiguous ? "多处同文，无法定位" : "未找到对应原话"}</small>
                      </div>
                    )}
                  </li>
                ))}
              </ul>
            </div>
          ))}
        </section>
      )}
      {newer && (
        <button
          className="brief-stale"
          type="button"
          onClick={() => follow({ answer: newer.id, label: "Codex 后续回复" })}
        >
          Codex 在 {timeOf.format(newer.completed_at ?? newer.created_at)}{" "}
          又有回复，结论可能已经改变。查看回复
        </button>
      )}
    </>
  )
}

function SummaryNotice({ topic }: { topic: Topic }) {
  const { finish } = useReading()
  const round = topic.rounds.at(-1)
  const problem = topic.info.error ?? topic.sync_error ?? round?.summary.error
  const state = round?.summary.status
  const stopped =
    problem || state === "failed" || state === "unknown" || state === "superseded" || state === "empty"
  const note =
    problem ??
    (state === "empty"
      ? "没有收到可供总结的回复。"
      : stopped
        ? "本轮暂无可用总结。"
        : state === "completed"
          ? "正在同步正文。"
          : "总结完成后会自动显示在这里。")
  return (
    <div className="summary-notice" role="status">
      {!stopped && topicBusy(topic.info) && <span className="spinner" />}
      <span>
        {round && `第 ${topic.rounds.length} 轮 · `}
        {topicState(topic.info)}
      </span>
      <span>{note}</span>
      {stopped && (
        <button type="button" onClick={finish}>
          回到讨论
        </button>
      )}
    </div>
  )
}

function SummaryBody({ item }: { item: Timeline["summaries"][number] }) {
  const { follow } = useReading()
  const { round, turn, newer, summary } = item
  const when = turn.completed_at ?? turn.created_at
  const time = timeOf.format(when)
  const day = age(when)
  const later = round.posts.flatMap((post) =>
    post.replies.filter((r) => r.status === "completed" && r.updated_at > when),
  )
  return (
    <>
      <div className="summary-author">
        <AgentIcon agent="codex" size={19} />
        Codex
        <time dateTime={new Date(when).toISOString()}>{day === time ? time : `${day} ${time}`}</time>
        <button type="button" onClick={() => follow({ answer: turn.id, label: `第 ${item.number} 轮总结` })}>
          在讨论中查看 <Icon name="openLink" size={15} />
        </button>
      </div>
      {later.length > 0 ? (
        <div className="summary-update">
          <span>另有 {later.length} 条回复未纳入总结</span>
          {later.map((reply) => (
            <button
              key={reply.id}
              type="button"
              onClick={() => follow({ answer: reply.id, label: `${nameOf(reply.agent)} 的后续回复` })}
            >
              {nameOf(reply.agent)} <Icon name="openLink" size={13} />
            </button>
          ))}
        </div>
      ) : !newer && round.posts.some((p) => p.created_at > when) ? (
        <p className="summary-update">本轮有新发言，未包含在这份总结中。</p>
      ) : null}
      <Findings summary={summary} newer={newer} />
      {summary.body && (
        <>
          {summary.points.length > 0 && <h2 className="summary-subtitle">综合全文</h2>}
          <Prose text={summary.body} />
        </>
      )}
    </>
  )
}

export function SummaryView({ topic, summaries }: { topic: Topic; summaries: Timeline["summaries"] }) {
  const latest = summaries[0]
  const [selected, select] = useState(latest?.turn.id)
  const current = summaries.find((s) => s.turn.id === selected) ?? latest
  return (
    <div className="summary-page">
      <div className="summary-heading">
        <h1>讨论总结</h1>
        {summaries.length > 1 ? (
          <select aria-label="总结轮次" value={current?.turn.id} onChange={(e) => select(e.target.value)}>
            {summaries.map((s) => (
              <option key={s.turn.id} value={s.turn.id}>
                第 {s.number} 轮{s === latest ? " · 最新" : ""}
              </option>
            ))}
          </select>
        ) : (
          current && <span>第 {current.number} 轮</span>
        )}
      </div>
      {(!latest || latest.round !== topic.rounds.at(-1) || topic.info.error || topic.sync_error) && (
        <SummaryNotice topic={topic} />
      )}
      {current && <SummaryBody key={current.turn.id} item={current} />}
    </div>
  )
}

function Synthesis({
  topic,
  item,
  link,
  quote,
  disabled,
}: {
  topic: Topic
  item: Timeline["summaries"][number]
  link: boolean
  quote: Quote
  disabled: boolean
}) {
  const { turn, summary, newer } = item
  return (
    <Answer
      id={turn.id}
      agent="codex"
      tag="综合"
      when={turn.completed_at ?? turn.created_at}
      text={summary.body}
      original={turn.answer}
      quote={quote}
      disabled={disabled}
      link={link && topic.info.thread ? <CodexLink id={topic.info.thread.id} /> : null}
    >
      <Findings summary={summary} newer={newer} />
    </Answer>
  )
}

type Props = { topic: Topic; quote: Quote; disabled: boolean; retry: (note: Note, agent: string) => void }
function Invitation({
  topic,
  post,
  round,
  index,
  scope,
  queued,
  first,
  quote,
  retry,
  inspect,
  disabled,
}: Props & {
  post: Post
  round: Round
  index: number
  scope?: string
  queued: Set<string>
  first: boolean
  inspect: () => void
}) {
  const note = post.request
  const target = note.to === "all" ? "全体助手" : nameOf(note.to)
  let invitation = note.to === "none" ? target : `点名 ${target}`
  if (note.to === "reviewers" && post.replies.length < topic.info.members.length) {
    const names = post.replies.map((r) => nameOf(r.agent)).join("、")
    invitation = names ? `点名 ${names}` : "本轮已无可用助手"
  }
  const from = post.stage
    ? `主持 · 互评 ${post.stage}/2`
    : note.source_thread
      ? note.project
        ? "Codex · 项目任务"
        : "Codex"
      : undefined
  const label = [from, first && !from ? null : invitation, note.change ? "更新共同要求" : null]
    .filter(Boolean)
    .join(" · ")
  const latest = index === topic.rounds.length - 1
  const compact =
    post.replies.length === 2 &&
    post.replies.every((r) => r.status === "completed" && r.text.length <= 110 && !r.text.includes("\n"))
  const job = post.dispatch
  const reading = post.reading
  return (
    <div className="turn">
      {!first && post === round.posts[0] && (
        <div className="round-title">
          第 {index + 1} 轮 · {latest ? topicState(topic.info) : phases[round.summary.status]}
        </div>
      )}
      <Question
        first={first}
        text={note.question}
        title={topic.info.title}
        source={label}
        context={note.context}
      />
      {job && job.status !== "completed" && (
        <p className={job.error ? "problem" : "waiting"} role="status">
          {job.error ?? (job.status === "running" ? "Codex 正在回复…" : phases[job.status])}
        </p>
      )}
      {!!post.replies.length && (
        <div className={compact ? "voices pair" : "voices"}>
          {post.replies.map((reply) => {
            const done = reply.status === "completed"
            const partner =
              topic.info.members.length === 2 ? topic.info.members.find((n) => n !== reply.agent) : undefined
            const sync = syncLabel(reply, queued.has(reply.id))
            return (
              <Answer
                key={reply.id}
                id={reply.id}
                execution={reply}
                agent={reply.agent}
                when={reply.updated_at}
                text={done ? reply.text : ""}
                quote={quote}
                partner={partner}
                note={sync}
                disabled={disabled}
                actions={
                  reading
                    ? [{ icon: "source", label: `回答依据 · ${reading.included.length} 条`, run: inspect }]
                    : []
                }
              >
                {reply.status === "waiting" && (
                  <p role="status" className="waiting">
                    等待上一条回复
                  </p>
                )}
                {reply.status === "running" && (
                  <>
                    <p role="status" className="waiting">
                      正在回复…
                    </p>
                    {reply.text && <div className="preview">{reply.text}</div>}
                  </>
                )}
                {reply.status === "cancelled" && (
                  <p className="interrupted">旧轮次已结束，这条回复不参与综合。</p>
                )}
                {reply.status === "failed" && (
                  <div className="interrupted" role="status">
                    <span>{reply.error ?? "回复失败"}</span>
                    {latest && (
                      <button type="button" disabled={disabled} onClick={() => retry(note, reply.agent)}>
                        <Icon name="retry" size={14} />
                        重新提问
                      </button>
                    )}
                  </div>
                )}
                {reading && done && reading.scope !== scope && (
                  <p className="interrupted">依据此前的共同要求，后续已更新</p>
                )}
                {reading && done && reading.omitted.length > 0 && (
                  <button type="button" className="omitted" onClick={inspect}>
                    有 {reading.omitted.length} 条记录未带入，查看依据
                  </button>
                )}
                {done && ["unknown", "failed"].includes(reply.sync) && <p className="problem">{sync}</p>}
              </Answer>
            )
          })}
        </div>
      )}
    </div>
  )
}
export function Discussion(props: Props & { history: Timeline }) {
  const { topic, quote, disabled } = props
  const [inspect, setInspect] = useState<Post>()
  const { events, scope, queued } = props.history
  const last = topic.rounds.at(-1)
  const link =
    topic.info.binding === "ready" &&
    last?.summary.status === "completed" &&
    !topic.waiting &&
    !last.posts.some((p) => p.replies.some((r) => r.status === "failed" || r.status === "cancelled"))
  return (
    <>
      {events.map((event) => {
        if (event.kind === "post")
          return (
            <Invitation
              key={event.key}
              {...props}
              post={event.post}
              index={event.index}
              round={event.round}
              scope={scope}
              queued={queued}
              first={event.post === topic.rounds[0]?.posts[0]}
              inspect={() => setInspect(event.post)}
            />
          )
        const { turn } = event
        if (event.kind === "question")
          return <Question key={event.key} text={turn.question} source="来自 Codex 聊天" />
        const item = props.history.byTurn.get(turn.id)
        if (item) {
          return (
            <Synthesis
              key={event.key}
              topic={topic}
              item={item}
              link={link && last === item.round}
              quote={quote}
              disabled={disabled}
            />
          )
        }
        if (!turn.answer)
          return (
            <p key={event.key} className="waiting">
              {turn.status === "running" ? "Codex 正在回复…" : "本次回复已结束"}
            </p>
          )
        return (
          <div key={event.key} className="voices">
            <Answer
              tag={event.job?.kind === "host" ? "主持" : undefined}
              id={turn.id}
              agent="codex"
              when={event.when}
              text={turn.answer}
              quote={quote}
              disabled={disabled}
            />
          </div>
        )
      })}
      {inspect && <ReadingDetails topic={topic} post={inspect} close={() => setInspect(undefined)} />}
    </>
  )
}
