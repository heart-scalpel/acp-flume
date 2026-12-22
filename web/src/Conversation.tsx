import { useMutation } from "@tanstack/react-query"
import { type ReactNode, useMemo, useState } from "react"
import type { Action } from "./Actions"
import { api, refresh } from "./api"
import { Composer } from "./Composer"
import type { Agent, Exchange, HostCommand, Note } from "./contract"
import { defaultRoute, Info, RouteDialog } from "./Dialogs"
import { Discussion, Progress, SummaryView } from "./Discussion"
import { hostState, timeline } from "./discussionState"
import { addQuote, type Draft, type Edit, type Room } from "./drafts"
import { Reader } from "./Reader"
import { type Quote, Transcript } from "./Transcript"
import { Retry, Tool } from "./ui"

type Props = {
  agents: Agent[]
  bar: (views?: ReactNode) => ReactNode
  room?: Room
  offline: boolean
  draft: Draft
  edit: Edit
  commit: () => void
  sending: boolean
  error?: string
  warning?: string
}
export function Conversation(props: Props) {
  const { agents, room, offline, draft, edit, commit, sending, error, warning } = props
  const topic = room && "rounds" in room ? room : undefined
  const history = useMemo(() => topic && timeline(topic), [topic])
  const session = room && "turns" in room ? room : undefined
  const [dialog, show] = useState<"route" | "info" | Exchange>()
  const [focus, requestFocus] = useState(0)
  const focusInput = () => requestFocus((n) => n + 1)
  const latest = session?.turns.at(-1)
  const round = topic?.rounds.at(-1)
  const operations = useMutation({
    mutationFn: (run: () => Promise<unknown>) => run(),
    onSettled: refresh,
  })
  const busy = operations.isPending || sending
  const disabled = busy || offline
  const run = (task: () => Promise<unknown>) => {
    if (!disabled) operations.mutate(task)
  }
  const stop = latest?.status === "running" ? () => run(() => api.cancel(latest.request.id)) : undefined
  const quote: Quote = (author, text, partner) => {
    if (busy) return
    edit(addQuote(draft, author, text, partner))
    focusInput()
  }
  function repeat(turn: Exchange) {
    if (turn.request.project || !session || stop) return
    const { agent, question, context } = turn.request
    run(() =>
      api.ask({
        id: crypto.randomUUID(),
        agent,
        session_id: session.info.id,
        question,
        context,
        target: turn.destination === "inline" ? draft.route.id : turn.destination,
      }),
    )
  }
  function revise(note: Note, agent: string) {
    edit({
      question: note.question,
      context: note.context ?? "",
      to: agent,
      hosted: false,
      change: false,
      beforeQuote: undefined,
    })
    focusInput()
  }
  function control(action: HostCommand["action"]) {
    if (!topic) return
    run(() => api.host(topic.info.id, { id: crypto.randomUUID(), epoch: topic.rounds.length, action }))
  }
  function close() {
    show(undefined)
  }
  const actions: Action[] = []
  if (topic && hostState(round).canStart)
    actions.push({
      label: "请 Codex 主持两轮互评",
      icon: "resume",
      run: () => control("start"),
      disabled,
    })
  const single = !!session || (!room && draft.members.length === 1)
  if (session) actions.push({ label: "会话详情", icon: "details", run: () => show("info") })
  const problem = operations.error?.message ?? topic?.info.error ?? topic?.sync_error ?? round?.summary.error
  const editor = (
    <>
      {warning && <Retry message={warning} retry={refresh} />}
      {problem && (
        <div className="failure" role="alert">
          <span>{problem}</span>
          {operations.error ? (
            <Tool name="close" label="关闭提示" onClick={() => operations.reset()} />
          ) : (
            topic?.info.error &&
            topic.info.binding !== "unknown" && (
              <button
                type="button"
                disabled={disabled}
                onClick={() => run(() => api.retryTopic(topic.info.id))}
              >
                重新核对
              </button>
            )
          )}
        </div>
      )}
      {topic && <Progress topic={topic} control={control} disabled={disabled} />}
      <Composer
        agents={agents}
        room={room}
        offline={offline}
        draft={draft}
        edit={edit}
        commit={commit}
        sending={busy}
        error={error}
        actions={actions}
        chooseRoute={single ? () => show("route") : undefined}
        stop={stop}
        focus={focus}
      />
    </>
  )
  const completed = topic
    ? [
        ...topic.rounds.flatMap((r) =>
          r.posts.flatMap((p) => p.replies.filter((a) => a.status === "completed").map((a) => a.id)),
        ),
        ...topic.dialogue.filter((turn) => turn.answer && turn.status === "completed").map((t) => t.id),
      ]
    : []
  return (
    <>
      {!room ? (
        <main className="start">
          <h1>想解决什么问题？</h1>
          {agents.filter((agent) => agent.name !== "codex").length > 1 && (
            <p className="start-guide">选一位单独问，选多位对照观点和依据。</p>
          )}
          {editor}
        </main>
      ) : (
        <Reader
          bar={props.bar}
          footer={editor}
          completed={completed}
          highlights={history?.highlights}
          citations={history?.citations}
          summary={topic && history && <SummaryView topic={topic} summaries={history.summaries} />}
        >
          {session &&
            (session.turns.length ? (
              <Transcript
                turns={session.turns}
                title={session.info.title}
                origin={session.info.origin}
                quote={quote}
                deliver={show}
                retry={repeat}
                busy={!!stop || disabled}
              />
            ) : (
              <h1>{session.info.title}</h1>
            ))}
          {topic &&
            history &&
            (topic.rounds.length ? (
              <Discussion topic={topic} history={history} quote={quote} retry={revise} disabled={disabled} />
            ) : (
              <h1>{topic.info.title}</h1>
            ))}
        </Reader>
      )}
      {session && dialog === "info" && <Info session={session} close={close} />}
      {dialog === "route" && (
        <RouteDialog
          origin={session?.info.origin}
          current={draft.route}
          close={close}
          select={(route) => {
            edit({ route })
            close()
          }}
        />
      )}
      {typeof dialog === "object" && (
        <RouteDialog
          origin={session?.info.origin}
          current={defaultRoute(session?.info.origin)}
          exchange={dialog}
          close={close}
          select={(route) => {
            run(() => api.deliver(dialog.request.id, { id: crypto.randomUUID(), target: route.id }))
            close()
          }}
        />
      )}
    </>
  )
}
