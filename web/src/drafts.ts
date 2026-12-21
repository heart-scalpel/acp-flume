import { useMutation } from "@tanstack/react-query"
import { useMemo, useState } from "react"
import { api, queries, refresh } from "./api"
import type { Agent, Session, Topic } from "./contract"
import { defaultRoute, type Route } from "./Dialogs"
import { nameOf } from "./ui"

export type Room = Session | Topic
export type Draft = {
  id: string
  question: string
  context: string
  members: string[]
  title: string
  route: Route
  to: string
  hosted: boolean
  change: boolean
  beforeQuote?: { question: string; context: string; to: string; hosted: boolean }
}
export type Edit = (patch: Partial<Draft>) => void
const invitation = "你怎么看这条意见？"
const reserved = new Set(["all", "none", "reviewers"])
export function availableAgents(agents: Agent[]) {
  return agents
    .filter((a) => !reserved.has(a.name))
    .sort((a, b) => Number(a.name === "codex") - Number(b.name === "codex"))
}
function fresh(agents: Agent[], room?: Room): Draft {
  const reviewers = agents.map((a) => a.name)
  const members = room
    ? "rounds" in room
      ? room.info.members
      : [room.info.agent]
    : reviewers.length >= 2 && reviewers[1] !== "codex"
      ? reviewers.slice(0, 2)
      : reviewers.slice(0, 1)
  return {
    id: crypto.randomUUID(),
    question: "",
    context: "",
    title: "",
    members,
    route: defaultRoute(room?.info.origin),
    to: "none",
    hosted: false,
    change: false,
  }
}
export function chooseMembers(members: string[], name: string) {
  if (name === "codex") return members.includes(name) ? [] : ["codex"]
  const previous = members.filter((n) => n !== "codex")
  return previous.includes(name) ? previous.filter((n) => n !== name) : [...previous, name]
}
export function mention(question: string, members: string[]): Partial<Draft> {
  const match = /^@([\w.-]+)\s+/i.exec(question)
  const token = match?.[1]?.toLowerCase()
  if (!match || !token) return { question }
  const to =
    token === "all"
      ? "reviewers"
      : ["codex", ...members].find((n) => n.toLowerCase() === token || nameOf(n).toLowerCase() === token)
  return to ? { to, hosted: false, question: question.slice(match[0].length) } : { question }
}
export function addQuote(draft: Draft, author: string, text: string, partner?: string): Partial<Draft> {
  const { question, context, to, hosted } = draft
  const full = `引用 ${nameOf(author)} 的回复\n${text}`
  return {
    beforeQuote: draft.beforeQuote ?? { question, context, to, hosted },
    context: full,
    question: partner && !question.trim() ? invitation : question,
    to: partner ?? to,
    hosted: partner ? false : hosted,
  }
}
export function removeQuote(draft: Draft): Partial<Draft> {
  const previous = draft.beforeQuote
  return previous
    ? {
        ...previous,
        question: draft.question === invitation ? previous.question : draft.question,
        beforeQuote: undefined,
      }
    : { context: "" }
}

type Attempt = { origin: string; draft: Draft; epoch: number }
async function submit({ origin, draft, epoch }: Attempt) {
  const base = { id: draft.id, question: draft.question.trim(), context: draft.context }
  if (origin.startsWith("topic/")) {
    const revise = draft.to === "all"
    const topic = await api.post(origin.slice(6), {
      ...base,
      to: draft.to,
      epoch,
      change: !revise && draft.change,
      hosted: revise && draft.hosted,
    })
    return { key: origin, topic }
  }
  if (origin === "new" && draft.members.length > 1) {
    const topic = await api.discuss({
      ...base,
      members: draft.members,
      title: draft.title.trim() || null,
      hosted: draft.hosted,
    })
    return { key: `topic/${topic.info.id}`, topic }
  }
  const agent = draft.members[0]
  if (!agent) throw new Error("请选择一位助手。")
  const turn = await api.ask({
    ...base,
    agent,
    session_id: origin === "new" ? undefined : origin,
    target: draft.route.id,
  })
  return { key: turn.session_id, turn }
}

type Entry = { draft: Draft; pending?: boolean; error?: string; epoch?: number }
// Drafts and requests belong to a route, not to the mounted input. A late
// acknowledgement must not take over the page or clear a different draft.
export function useDrafts(
  key: string,
  agents: Agent[],
  room: Room | undefined,
  open: (origin: string, next: string) => void,
) {
  const [entries, setEntries] = useState<Record<string, Entry>>({})
  const entry = entries[key]
  const draft = useMemo(() => entry?.draft ?? fresh(agents, room), [entry, agents, room])
  const epoch = room && "rounds" in room ? room.rounds.length : 0
  const send = useMutation({
    mutationFn: submit,
    onSuccess: (result, { origin, draft: sent }) => {
      if (result.topic) queries.setQueryData(["desk", "topic", result.topic.info.id], result.topic)
      setEntries((previous) => {
        if (previous[origin]?.draft.id !== sent.id) return previous
        const next = { ...previous }
        delete next[origin]
        if (result.turn && sent.route.id !== "new" && !next[result.key]) {
          next[result.key] = {
            draft: { ...sent, id: crypto.randomUUID(), question: "", context: "", beforeQuote: undefined },
          }
        }
        return next
      })
      open(origin, result.key)
    },
    onError: (error, attempt) => {
      setEntries((previous) =>
        previous[attempt.origin]?.draft.id !== attempt.draft.id
          ? previous
          : {
              ...previous,
              [attempt.origin]: { draft: attempt.draft, error: error.message, epoch: attempt.epoch },
            },
      )
    },
    onSettled: refresh,
  })
  const edit: Edit = (patch) => {
    if (entry?.pending) return
    const id = crypto.randomUUID()
    setEntries((previous) => ({
      ...previous,
      [key]: { draft: { ...(previous[key]?.draft ?? draft), ...patch, id } },
    }))
  }
  function commit() {
    if (entry?.pending || !draft.question.trim()) return
    setEntries((previous) => ({ ...previous, [key]: { draft, pending: true } }))
    send.mutate({ origin: key, draft, epoch: entry?.epoch ?? epoch })
  }
  return { draft, edit, commit, sending: !!entry?.pending, error: entry?.error }
}
