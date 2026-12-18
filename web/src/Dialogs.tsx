import { useInfiniteQuery } from "@tanstack/react-query"
import { ArrowLeftRight, Check, CornerUpLeft, Globe, MessageSquare, Plus, Search } from "lucide-react"
import { type ReactNode, useEffect, useState } from "react"
import { api } from "./api"
import type { Exchange, Session, Thread } from "./contract"
import { CopyButton, Loading, Modal, nameOf, Retry } from "./ui"

export function ContextDialog({
  initial,
  save,
  close,
  limit,
}: {
  initial: string
  save: (value: string) => void
  close: () => void
  limit: number
}) {
  const [value, setValue] = useState(initial)
  return (
    <Modal title="补充上下文" close={close}>
      <p className="hint">
        粘贴与本轮问题有关的事实、约束或摘录。内容会随问题发送给所选助手，请先移除敏感信息。
      </p>
      <textarea
        className="context-field"
        rows={8}
        placeholder="例如，方案要点、必须满足的约束和还没验证的风险…"
        aria-label="上下文内容"
        value={value}
        maxLength={8000}
        onChange={(event) => setValue(event.target.value)}
      />
      <div className="dialog-footer">
        <span className={value.length > limit ? "counter danger" : "counter"}>
          {value.length} / {limit}
        </span>
        <button type="button" className="secondary" onClick={close}>
          取消
        </button>
        <button
          type="button"
          className="primary"
          disabled={value.length > limit}
          onClick={() => save(value.trim())}
        >
          {!value.trim() && initial ? "移除" : "保存"}
        </button>
      </div>
    </Modal>
  )
}

export type Route = Pick<Thread, "id" | "title">
export const onlyWeb: Route = { id: "web", title: "仅在 Web" }
const newThread: Route = { id: "new", title: "新建 Codex 聊天" }
export function defaultRoute(origin: string | null | undefined): Route {
  return origin ? { id: origin, title: "发起聊天" } : onlyWeb
}

function Option({
  icon,
  name,
  note,
  active,
  disabled = false,
  choose,
}: {
  disabled?: boolean
  icon: ReactNode
  name: string
  note?: string
  active: boolean
  choose: () => void
}) {
  return (
    <button type="button" className="option" onClick={choose} aria-pressed={active} disabled={disabled}>
      {icon}
      <span className="option-label">
        <span>{name}</span>
        {disabled ? <small>已尝试回传，请核对聊天</small> : note && <small>{note}</small>}
      </span>
      {active && <Check size={16} className="selected-check" />}
    </button>
  )
}

export function RouteDialog({
  origin,
  current,
  close,
  select,
  exchange,
}: {
  origin?: string | null
  current: Route
  close: () => void
  select: (route: Route) => void
  exchange?: Exchange
}) {
  const manual = Boolean(exchange)
  const unavailable = new Set(
    exchange?.deliveries.flatMap((d) => (d.status === "failed" ? [] : [d.target, d.thread?.id])),
  )
  const [chosen, setChosen] = useState(unavailable.has(current.id) ? onlyWeb : current)
  const [input, setInput] = useState("")
  const [search, setSearch] = useState("")
  useEffect(() => {
    const handle = setTimeout(() => setSearch(input.trim()), 250)
    return () => clearTimeout(handle)
  }, [input])
  const threads = useInfiniteQuery({
    queryKey: ["threads", search],
    initialPageParam: null as string | null,
    queryFn: ({ pageParam, signal }) => api.threads(search, pageParam, signal),
    getNextPageParam: (last) => last.cursor,
    retry: false,
    staleTime: 15_000,
  })
  const all = threads.data?.pages.flatMap((page) => page.items) ?? []
  const options = all.filter((t) => t.id !== origin)
  return (
    <Modal title={manual ? "回传这条回复" : "选择回传位置"} close={close}>
      <p className="hint">
        {manual
          ? "将本轮问题和完整回复发送至选定聊天。"
          : "仅影响之后发送的问题。选择新建聊天只对下一轮生效。"}
      </p>
      <div className="route-list">
        {!manual && (
          <Option
            icon={<Globe />}
            name={onlyWeb.title}
            active={chosen.id === "web"}
            choose={() => setChosen(onlyWeb)}
          />
        )}
        {origin && (
          <Option
            icon={<CornerUpLeft />}
            name="发起聊天"
            disabled={unavailable.has(origin)}
            note={all.find((t) => t.id === origin)?.title ?? `Codex · ${origin.slice(-8)}`}
            active={chosen.id === origin}
            choose={() => setChosen(defaultRoute(origin))}
          />
        )}
        <Option
          icon={<Plus />}
          name={newThread.title}
          disabled={unavailable.has("new")}
          active={chosen.id === "new"}
          choose={() => setChosen(newThread)}
        />
      </div>
      <label className="search-box">
        <Search size={16} />
        <input
          type="search"
          value={input}
          placeholder="搜索已有 Codex 聊天"
          maxLength={100}
          aria-label="搜索已有 Codex 聊天"
          onChange={(e) => setInput(e.target.value)}
        />
      </label>
      <div className="thread-list">
        {threads.isLoading || input.trim() !== search ? (
          <Loading compact />
        ) : threads.error ? (
          <Retry message={threads.error.message} retry={threads.refetch} />
        ) : options.length === 0 ? (
          <p className="empty-note">没有匹配的聊天</p>
        ) : (
          options.map((t) => (
            <Option
              key={t.id}
              icon={<MessageSquare />}
              name={t.title}
              disabled={unavailable.has(t.id)}
              note={t.id.slice(-8)}
              active={chosen.id === t.id}
              choose={() => setChosen(t)}
            />
          ))
        )}
        {threads.hasNextPage && (
          <button
            type="button"
            className="more quiet"
            disabled={threads.isFetchingNextPage}
            onClick={() => void threads.fetchNextPage()}
          >
            {threads.isFetchingNextPage ? "加载中…" : "加载更多"}
          </button>
        )}
      </div>
      <div className="route-confirm">
        <div className="route-summary">
          <span>
            {chosen.id === "web"
              ? manual
                ? "请选择回传位置"
                : "仅保存在本机"
              : chosen.id === "new"
                ? "交给 Codex 开始第一轮"
                : `加入队列 · ${chosen.title}`}
          </span>
        </div>
        <button
          type="button"
          className="primary"
          disabled={(manual && chosen.id === "web") || unavailable.has(chosen.id)}
          onClick={() => select(chosen)}
        >
          {manual ? "确认回传" : "确认"}
        </button>
      </div>
    </Modal>
  )
}

export function Guide({ close }: { close: () => void }) {
  return (
    <Modal title="在 Codex 和 Web 之间协作" close={close}>
      <div className="guide">
        <section>
          <h3>让多人一起评审</h3>
          <p>
            选择「新建讨论」，或在 Codex 里说「用 $acp-flume 请 Claude 和 agy 发起实时讨论」。
            每个议题绑定一个新 Codex
            聊天。这里实时显示原文，收齐后综合一次。聊天开着时，尚未同步的原文会随下一次发给 Codex
            的提问或综合一起送达，不会逐条触发回答。
          </p>
          <p>
            讨论区和绑定聊天的发言、上下文及最终回答对成员公开。选「仅发布」不要求回答，输入 @
            加名字和空格只点名一人。下次作答会自动带入公开记录，点「回答依据」核对原文和缺失项。
          </p>
          <p>
            勾选「更新共同要求」让全员知道范围已变，无需全员重答。选「新一轮」会停止旧评审并重新点名全体。委托
            Codex 主持后会再互评两轮，暂停后已发出的邀请可以答完。
          </p>
        </section>
        <section>
          <h3>只请一位助手</h3>
          <p>
            安装本机技能后，在聊天里直接说明要请哪位助手协作。Codex 会提取相关上下文，默认在发起聊天里回答。
          </p>
          <blockquote>用 $acp-flume 请 Claude 评审刚才的方案，只发目标和约束。</blockquote>
        </section>
        <section>
          <h3>在这里继续追问</h3>
          <p>
            从左侧打开会话，展开上下文查看实际发送的资料。来自 Codex
            的会话默认回传给发起聊天。切换助手请新建会话。
          </p>
        </section>
        <section>
          <h3>
            <ArrowLeftRight size={16} />
            选择回传位置
          </h3>
          <p>
            已有聊天收到的是排队消息，打开该聊天后可查看或继续处理。新聊天会启动第一轮。单条回复也可以单独回传。
          </p>
        </section>
      </div>
    </Modal>
  )
}

export function Info({ session, close }: { session: Session; close: () => void }) {
  const { info } = session
  return (
    <Modal title="会话详情" close={close}>
      <dl className="info">
        <dt>协作助手</dt>
        <dd>
          {nameOf(info.agent)} · {info.count} 轮对话
        </dd>
        <dt>ACP 会话编号</dt>
        <dd>
          <code>{info.id}</code>
          <CopyButton text={info.id} label="复制会话编号" />
        </dd>
        <dt>发起位置</dt>
        <dd>
          {info.origin ? (
            <>
              <a className="to-codex" href={`codex://threads/${info.origin}`} title="在 Codex 中打开发起聊天">
                <code>Codex · {info.origin}</code>
              </a>
              <CopyButton text={info.origin} label="复制聊天编号" />
            </>
          ) : (
            "Web"
          )}
        </dd>
      </dl>
      <p className="hint">记录保存在本机。助手进程空闲释放或服务重启后，将提取此会话近期成功问答继续交流。</p>
    </Modal>
  )
}
