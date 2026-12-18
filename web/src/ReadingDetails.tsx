import { ChevronRight } from "lucide-react"
import type { Post, Topic } from "./contract"
import { Modal, nameOf, timeOf } from "./ui"

type Source = { title: string; text: string; when: number }

function sources(topic: Topic) {
  const records = new Map<string, Source>()
  const jobs = new Map<string, string>()
  for (const round of topic.rounds) {
    jobs.set(round.summary.id, "Codex 综合")
    for (const post of round.posts) {
      const req = post.request
      if (post.dispatch) jobs.set(post.dispatch.id, post.stage ? "Codex 主持提问" : "Codex 回复")
      records.set(`q:${req.id}`, {
        title: post.stage
          ? "主持邀请"
          : req.change
            ? "共同要求更新"
            : req.to === "all"
              ? "共同简报"
              : "公开发言",
        text: [req.question, req.context].filter(Boolean).join("\n\n"),
        when: post.created_at,
      })
      for (const reply of post.replies) {
        records.set(`a:${reply.id}`, { title: nameOf(reply.agent), text: reply.text, when: reply.updated_at })
      }
    }
  }
  for (const turn of topic.dialogue) {
    records.set(`u:${turn.id}`, { title: "绑定聊天提问", text: turn.question, when: turn.created_at })
    records.set(`c:${turn.id}`, {
      title: jobs.get(turn.client_id ?? "") ?? "Codex 回复",
      text: turn.answer,
      when: turn.completed_at ?? turn.created_at,
    })
  }
  return records
}

export function ReadingDetails({ topic, post, close }: { topic: Topic; post: Post; close: () => void }) {
  const reading = post.reading
  if (!reading) return null
  const records = sources(topic)
  function details(id: string) {
    const source = records.get(id)
    if (!source)
      return (
        <p key={id} className="hint">
          原文暂时不可用，请刷新讨论。
        </p>
      )
    return (
      <details key={id} className="reading-record">
        <summary>
          <ChevronRight size={14} aria-hidden="true" />
          <strong>{source.title}</strong>
          <span>{source.text}</span>
          <time>{timeOf.format(source.when)}</time>
        </summary>
        <div>{source.text}</div>
      </details>
    )
  }
  return (
    <Modal title="本次回答依据" close={close}>
      <p className="hint">
        {timeOf.format(reading.prepared_at)} 发给 {post.replies.map((r) => nameOf(r.agent)).join("、")}
        的公共正文共 {reading.characters.toLocaleString("zh-CN")} 字符，含本次邀请和 {reading.included.length}{" "}
        条记录。展开条目可查看完整原文。
        {reading.omitted.length > 0 && (
          <span className="danger">另有 {reading.omitted.length} 条因容量限制未带入，列在下方。</span>
        )}
      </p>
      <div className="reading-log">
        <h3>本次邀请</h3>
        {details(`q:${post.request.id}`)}
        <h3>已带入 · {reading.included.length} 条</h3>
        {reading.included.length === 0 && <p className="hint">发出邀请时还没有其他公开记录。</p>}
        {reading.included.map(details)}
        {reading.omitted.length > 0 && (
          <>
            <h3 className="danger">因容量限制未带入 · {reading.omitted.length} 条</h3>
            {reading.omitted.map(details)}
          </>
        )}
      </div>
    </Modal>
  )
}
