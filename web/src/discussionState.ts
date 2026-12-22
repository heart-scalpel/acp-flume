import type { ChatTurn, Dispatch, Post, Round, Topic, TopicInfo } from "./contract"
import { type Anchor, haystack, needle, parsePoints, type Reason, type Status } from "./points"
export const phases: Record<Dispatch["status"], string> = {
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

export function hostState(round: Round | undefined) {
  const hosting = !!round?.host && round.summary.status === "collecting"
  const paused = hosting && round?.host?.paused
  return {
    hosting,
    paused,
    invited: round?.posts.filter((p) => p.stage && p.replies.length).length ?? 0,
    canStart:
      round?.summary.status === "completed" || (!round?.host && round?.summary.status === "collecting"),
  }
}

type Job = { kind: "summary" | "host" | "post"; round: Round }
type Event = { when: number; key: string } & (
  | { kind: "post"; post: Post; round: Round; index: number }
  | { kind: "question"; turn: ChatTurn }
  | { kind: "answer"; turn: ChatTurn; job?: Job; newer?: ChatTurn }
)
export function timeline(topic: Topic) {
  const events: Event[] = []
  const jobs = new Map<string, Job>()
  const turns = new Map<string, Job>()
  const queued = new Set<string>()
  let scope: string | undefined
  function register(job: Dispatch, kind: Job["kind"], round: Round) {
    const ref = { kind, round }
    jobs.set(job.id, ref)
    if (job.turn_id) turns.set(job.turn_id, ref)
    if (job.status === "queued") for (const id of job.bundle?.replies ?? []) queued.add(id)
  }
  for (const [index, round] of topic.rounds.entries()) {
    register(round.summary, "summary", round)
    for (const post of round.posts) {
      if (post.request.change || post.request.to === "all") scope = post.request.id
      if (post.dispatch) register(post.dispatch, post.stage ? "host" : "post", round)
      events.push({ kind: "post", when: post.created_at, key: post.request.id, post, round, index })
    }
  }
  const jobOf = (turn: ChatTurn) => jobs.get(turn.client_id ?? "") ?? turns.get(turn.id)
  // The native chat order is authoritative, even when start times share a second.
  let newer: ChatTurn | undefined
  const changes = new Map<string, ChatTurn>()
  for (const turn of topic.dialogue.toReversed()) {
    const job = jobOf(turn)
    if (job?.kind === "summary") {
      if (newer) changes.set(turn.id, newer)
      if (turn.answer) newer = undefined
    } else if (!newer && job?.kind !== "host" && turn.answer && turn.status === "completed") newer = turn
  }
  for (const turn of topic.dialogue) {
    const job = jobOf(turn)
    if (!job && turn.question)
      events.push({ when: turn.created_at, key: `native-${turn.id}`, kind: "question", turn })
    if (turn.answer || (!job && turn.question))
      events.push({
        when: turn.completed_at ?? turn.created_at,
        key: turn.id,
        kind: "answer",
        turn,
        job,
        newer: changes.get(turn.id),
      })
  }
  events.sort((a, b) => a.when - b.when)
  const summaries = events
    .flatMap((event) => {
      if (
        event.kind !== "answer" ||
        event.job?.kind !== "summary" ||
        event.turn.status !== "completed" ||
        !event.turn.answer.trim()
      )
        return []
      const round = event.job.round
      const summary = summaryOf(round, event.turn)
      return [
        { round, number: topic.rounds.indexOf(round) + 1, turn: event.turn, newer: event.newer, summary },
      ]
    })
    .sort((a, b) => b.number - a.number)
  const highlights = new Map<string, Anchor[]>()
  const citations = new Map<string, Reference>()
  const byTurn = new Map(summaries.map((item) => [item.turn.id, item]))
  for (const { summary, number, turn } of summaries) {
    for (const point of summary.points) {
      const trail = point.citations.flatMap((c) => (c.answer ? [c.key] : []))
      for (const { answer, key, quote, agent, reason } of point.citations) {
        if (!answer) continue
        citations.set(key, {
          key,
          agent,
          quote,
          reason,
          answer,
          status: point.status,
          claim: point.claim,
          point: point.key,
          summary: turn.id,
          round: number,
          trail,
        })
        const anchors = highlights.get(answer) ?? []
        anchors.push({ key, quote })
        highlights.set(answer, anchors)
      }
    }
  }
  return { events, queued, scope, summaries, byTurn, highlights, citations }
}

export type Timeline = ReturnType<typeof timeline>

/** A matched citation, with the conclusion it supports. */
export type Reference = {
  key: string
  agent: string
  quote: string
  reason?: Reason
  answer: string
  status: Status
  claim: string
  point: string
  summary: string
  round: number
  /** Matched citations of the same conclusion, in the host's order. */
  trail: string[]
}

export function summaryOf(round: Round, turn: ChatTurn) {
  const parsed = parsePoints(turn.answer)
  if (!parsed?.points.length) return { body: turn.answer, points: [] }
  const until = turn.completed_at ?? turn.created_at
  // An objection may repeat an earlier claim verbatim. Never substitute a
  // different invitation, an earlier round or a later follow-up for its source.
  const replies = round.posts.flatMap((post, i) =>
    post.replies
      .filter((r) => r.status === "completed" && r.updated_at <= until)
      .map((r) => ({ agent: r.agent.toLowerCase(), text: haystack(r.text), id: r.id, position: i + 1 })),
  )
  let number = 0
  return {
    body: parsed.body,
    points: parsed.points.map((point, i) => {
      const citations = point.citations.map((citation, j) => {
        const exact = needle(citation.quote)
        const matches = replies.filter(
          (r) =>
            r.agent === citation.agent &&
            (!citation.position || r.position === citation.position) &&
            exact &&
            r.text.includes(exact),
        )
        const source = matches.length === 1 ? matches[0] : undefined
        return {
          ...citation,
          key: `${turn.id}-q${i}-${j}`,
          answer: source?.id,
          ambiguous: matches.length > 1,
          number: source ? ++number : 0,
        }
      })
      const unsupported = citations.some((c) => !c.answer)
      const status: Status =
        unsupported && (point.status === "refuted" || point.status === "conclusion")
          ? "unverified"
          : point.status
      return { claim: point.claim, status, key: `${turn.id}-p${i}`, citations }
    }),
  }
}
