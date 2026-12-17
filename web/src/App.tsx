import {
  ArrowUpRight,
  BookOpen,
  Cable,
  CircleHelp,
  Info as InfoIcon,
  MessagesSquare,
  PanelLeft,
  Plus,
  Search,
  X,
} from "lucide-react"
import { useEffect, useRef, useState } from "react"
import { useConnection, useSession, useTopic, useWorkspace } from "./api"
import { Conversation, type Draft } from "./Conversation"
import type { Summary, TopicInfo } from "./contract"
import { Guide, Info } from "./Dialogs"
import { Discussion, type TopicDraft, topicState } from "./Discussion"
import { AgentIcon, dateOf, Loading, nameOf, Retry, timeOf } from "./ui"

import { isId } from "./validate.cjs"

function currentId() {
  const hash = location.hash.slice(1)
  if (hash === "topic/new" || (hash.startsWith("topic/") && isId(hash.slice(6)))) return hash
  return isId(hash) ? hash : ""
}

type Row = Summary | TopicInfo

function grouped(sessions: Row[]) {
  const start = new Date()
  start.setHours(0, 0, 0, 0)
  const today = start.getTime()
  const yesterday = start.setDate(start.getDate() - 1)
  const groups = new Map<string, Row[]>()
  for (const item of sessions) {
    const label = item.updated_at >= today ? "今天" : item.updated_at >= yesterday ? "昨天" : "更早"
    const group = groups.get(label) ?? []
    group.push(item)
    groups.set(label, group)
  }
  return Array.from(groups)
}

function useSmall() {
  const [small, set] = useState(() => matchMedia("(max-width: 760px)").matches)
  useEffect(() => {
    const query = matchMedia("(max-width: 760px)")
    const change = () => set(query.matches)
    query.addEventListener("change", change)
    return () => query.removeEventListener("change", change)
  }, [])
  return small
}

function Sidebar({
  active,
  online,
  select,
  help,
  drawer,
}: {
  active: string
  online: boolean | null
  select: (id: string) => void
  help: () => void
  drawer?: () => void
}) {
  const workspace = useWorkspace()
  const [filter, setFilter] = useState("")
  const search = useRef<HTMLInputElement>(null)
  const word = filter.trim().toLowerCase()
  const sessions = [...(workspace.data?.sessions ?? []), ...(workspace.data?.topics ?? [])].sort(
    (left, right) => right.updated_at - left.updated_at,
  )
  const matches = sessions.filter((item) =>
    [item.title, ...("members" in item ? [...item.members, "讨论", "codex"] : [item.agent])].some((value) =>
      value.toLowerCase().includes(word),
    ),
  )
  useEffect(() => {
    const key = (event: globalThis.KeyboardEvent) => {
      if (
        (event.ctrlKey || event.metaKey) &&
        event.key.toLowerCase() === "k" &&
        !document.querySelector("dialog[open]:not(.drawer)")
      ) {
        event.preventDefault()
        search.current?.focus()
      }
    }
    window.addEventListener("keydown", key)
    return () => window.removeEventListener("keydown", key)
  }, [])
  return (
    <nav className="sidebar" aria-label="会话导航">
      <div className="brand">
        <img src="/flume.svg" width="29" height="29" alt="" />
        ACP Flume
        {drawer && (
          <button type="button" className="icon" onClick={drawer} aria-label="关闭侧栏">
            <X size={18} />
          </button>
        )}
      </div>
      <div className="side-tools">
        <div className="side-create">
          <button
            type="button"
            className="secondary new"
            onClick={() => {
              setFilter("")
              select("")
            }}
          >
            <Plus size={17} />
            新建会话
          </button>
          <button
            type="button"
            className="primary new"
            onClick={() => {
              setFilter("")
              select("topic/new")
            }}
          >
            <MessagesSquare size={16} /> 新建讨论
          </button>
        </div>
        <label className="search-box side-search">
          <Search size={16} />
          <input
            ref={search}
            type="search"
            value={filter}
            onChange={(e) => setFilter(e.target.value)}
            placeholder="搜索会话"
            aria-label="搜索会话"
          />
          {!filter && <kbd>⌘ K</kbd>}
        </label>
      </div>
      <div className="sessions">
        {workspace.isPending ? (
          <Loading compact />
        ) : workspace.error && !workspace.data ? (
          <Retry message="无法加载会话" retry={workspace.refetch} />
        ) : !matches.length ? (
          <div className="side-empty">
            {word ? (
              <>
                <p>没有匹配的会话</p>
                <button type="button" className="quiet" onClick={() => setFilter("")}>
                  清空搜索
                </button>
              </>
            ) : (
              <>
                <h2>最近会话</h2>
                <p>发送第一个问题后，会话会保存在这里。</p>
              </>
            )}
          </div>
        ) : (
          grouped(matches).map(([label, rows]) => (
            <section key={label}>
              <h2>{label}</h2>
              {rows.map((item) => {
                const topic = "members" in item
                const address = topic ? `topic/${item.id}` : item.id
                const busy = topic
                  ? !item.error &&
                    ["collecting", "pending", "sending", "queued", "running"].includes(item.state)
                  : item.status === "running"
                const failed = topic
                  ? item.error || ["failed", "unknown"].includes(item.state)
                  : item.status === "failed"
                return (
                  <button
                    type="button"
                    className="side-item"
                    key={address}
                    aria-current={active === address ? "page" : undefined}
                    onClick={() => select(address)}
                    title={item.title}
                  >
                    <span className="side-icon">
                      {topic ? <MessagesSquare size={16} /> : <AgentIcon agent={item.agent} size={16} />}
                    </span>
                    <span className="side-label">
                      <b>{item.title}</b>
                      <small>
                        {topic ? "实时讨论" : nameOf(item.agent)}
                        <span>·</span>
                        {topic ? topicState(item) : item.origin ? "Codex 发起" : "Web 发起"}
                      </small>
                    </span>
                    {busy ? (
                      <span className="spinner" role="status" aria-label="正在回复" />
                    ) : failed ? (
                      <span className="danger">{topic ? "待核对" : "失败"}</span>
                    ) : (
                      <time dateTime={new Date(item.updated_at).toISOString()}>
                        {(label === "今天" ? timeOf : dateOf).format(item.updated_at)}
                      </time>
                    )}
                  </button>
                )
              })}
            </section>
          ))
        )}
      </div>
      <div className="side-foot">
        <span role="status">
          <span className={online ? "dot" : online === false ? "dot offline" : "dot waiting"} />
          {online ? "本机服务在线" : online === false ? "正在重新连接" : "正在连接"}
        </span>
        <button type="button" className="icon" title="使用指南" aria-label="使用指南" onClick={help}>
          <CircleHelp size={17} />
        </button>
      </div>
    </nav>
  )
}

function Drawer({ children, close }: { children: React.ReactNode; close: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const el = dialog.current
    el?.showModal()
    return () => el?.close()
  }, [])
  return (
    <dialog
      className="drawer"
      aria-label="会话列表"
      ref={dialog}
      onCancel={close}
      onPointerDown={(e) => {
        if (e.target === e.currentTarget) close()
      }}
    >
      {children}
    </dialog>
  )
}

export function App() {
  const [id, setId] = useState(currentId)
  const [collapsed, setCollapsed] = useState(false)
  const [drawer, setDrawer] = useState(false)
  const [show, setShow] = useState<"info" | "guide" | null>(null)
  const small = useSmall()
  const workspace = useWorkspace()
  const discussing = id.startsWith("topic/")
  const key = discussing ? (id === "topic/new" ? "" : id.slice(6)) : id
  const active = useSession(discussing ? "" : id)
  const session = !discussing && id ? active.data : undefined
  const discussion = useTopic(discussing ? key : "")
  const topic = discussing && key ? discussion.data : undefined
  const selected = discussing ? discussion : active
  const online = useConnection()
  const drafts = useRef(new Map<string, Draft>())
  const topicDrafts = useRef(new Map<string, TopicDraft>())
  const title =
    topic?.info.title ??
    session?.info.title ??
    (discussing ? (key ? "实时讨论" : "新建讨论") : id ? "会话" : "新会话")
  useEffect(() => {
    document.title = `${title} · ACP Flume`
  }, [title])
  useEffect(() => {
    const change = () => {
      setId(currentId())
      setDrawer(false)
      setShow(null)
    }
    window.addEventListener("hashchange", change)
    return () => window.removeEventListener("hashchange", change)
  }, [])
  function select(value: string) {
    location.hash = value || "new"
    setDrawer(false)
    if (!value && !id) document.querySelector<HTMLTextAreaElement>(".composer textarea")?.focus()
  }
  const sidebar = (
    <Sidebar
      active={id}
      select={select}
      online={online}
      drawer={small ? () => setDrawer(false) : undefined}
      help={() => {
        setDrawer(false)
        setShow("guide")
      }}
    />
  )
  const agents = workspace.data?.agents ?? []
  return (
    <div className="app">
      {!small && !collapsed && sidebar}
      {small && drawer && <Drawer close={() => setDrawer(false)}>{sidebar}</Drawer>}
      <main>
        <header className="topbar">
          <button
            type="button"
            className="icon"
            title="切换侧栏"
            aria-label="切换侧栏"
            aria-expanded={small ? drawer : !collapsed}
            onClick={() => (small ? setDrawer(true) : setCollapsed(!collapsed))}
          >
            <PanelLeft size={18} />
          </button>
          <span className="sep" />
          <span className="page-title" title={title}>
            {title}
          </span>
          {session?.info.origin && (
            <a
              className="linked"
              href={`codex://threads/${session.info.origin}`}
              title="在 Codex 中打开发起聊天"
            >
              打开发起聊天 <ArrowUpRight size={14} />
            </a>
          )}
          <span className="bar-space" />
          {topic?.info.binding === "ready" && topic.info.thread ? (
            <a className="linked topic-link" href={`codex://threads/${topic.info.thread.id}`}>
              打开 Codex <ArrowUpRight size={14} />
            </a>
          ) : session ? (
            <button
              className="quiet"
              type="button"
              title="会话详情"
              aria-label="会话详情"
              onClick={() => setShow("info")}
            >
              <InfoIcon size={17} />
              <span>会话详情</span>
            </button>
          ) : (
            <button type="button" className="quiet" onClick={() => setShow("guide")}>
              <BookOpen size={16} />
              协作指南
            </button>
          )}
        </header>
        {online === false && (
          <div className="offline-banner" role="alert">
            本机连接已断开，正在重新连接…
          </div>
        )}
        {workspace.isPending || (key && selected.isPending) ? (
          <Loading />
        ) : workspace.error && !workspace.data ? (
          <Retry message={workspace.error.message} retry={workspace.refetch} />
        ) : key && selected.error && !selected.data ? (
          <Retry message={selected.error.message} retry={() => void selected.refetch()} />
        ) : discussing ? (
          <Discussion
            key={id}
            topic={topic}
            agents={agents}
            offline={online === false}
            drafts={topicDrafts.current}
            openTopic={(value) => {
              if (currentId() === "topic/new") select(`topic/${value}`)
            }}
          />
        ) : !agents.length && !session ? (
          <div className="unconfigured">
            <Cable size={26} />
            <h1>还没有可用的助手</h1>
            <p>在 config.yaml 中启用 Claude 或 agy 的同名直连路由，重启本机服务后刷新。</p>
            <button type="button" className="secondary" onClick={() => void workspace.refetch()}>
              重新加载
            </button>
          </div>
        ) : (
          <Conversation
            key={id}
            session={session}
            agents={agents}
            offline={online === false}
            drafts={drafts.current}
            openSession={(value) => {
              if (!currentId()) select(value)
            }}
          />
        )}
      </main>
      {show === "info" && session && <Info session={session} close={() => setShow(null)} />}
      {show === "guide" && <Guide close={() => setShow(null)} />}
    </div>
  )
}
