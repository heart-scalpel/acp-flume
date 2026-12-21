import { type ReactNode, useCallback, useEffect, useMemo, useState, useSyncExternalStore } from "react"
import { useConnection, useSession, useTopic, useWorkspace } from "./api"
import { Conversation } from "./Conversation"
import { availableAgents, useDrafts } from "./drafts"
import { History, Recents, Sidebar } from "./History"
import { Harnesses } from "./Levels"
import { Icon, Loading, Logo, Retry, Tool } from "./ui"
import { isId } from "./validate.cjs"

function currentId() {
  const hash = location.hash.slice(1)
  if (hash.startsWith("topic/") && isId(hash.slice(6))) return hash
  return isId(hash) ? hash : "new"
}

const smallScreen = matchMedia("(max-width: 959px)")
function onSizeChange(notify: () => void) {
  smallScreen.addEventListener("change", notify)
  return () => smallScreen.removeEventListener("change", notify)
}

export function App() {
  const [key, change] = useState(currentId)
  const [recent, show] = useState<"search" | "manage" | null>(null)
  const compact = useSyncExternalStore(onSizeChange, () => smallScreen.matches)
  const workspace = useWorkspace()
  const group = key.startsWith("topic/")
  const starting = key === "new"
  const single = useSession(starting || group ? "" : key)
  const discussion = useTopic(group ? key.slice(6) : "")
  const selected = group ? discussion : single
  const room = starting ? undefined : selected.data
  const online = useConnection()
  const agents = useMemo(() => availableAgents(workspace.data?.agents ?? []), [workspace.data?.agents])
  const select = useCallback((next: string) => {
    show(null)
    if (next !== currentId()) history.pushState(null, "", `#${next}`)
    change(next)
  }, [])
  const drafts = useDrafts(key, agents, room, (origin, next) => {
    if (currentId() === origin && origin !== next) select(next)
  })
  const title = room?.info.title
  useEffect(() => {
    document.title = title ? `${title} · Vennsay` : "Vennsay"
  }, [title])
  useEffect(() => {
    function sync() {
      change(currentId())
      show(null)
    }
    function keydown(event: KeyboardEvent) {
      if (event.isComposing || !(event.ctrlKey || event.metaKey) || event.key.toLowerCase() !== "k") return
      if (document.querySelector("dialog[open]:not(.history)")) return
      event.preventDefault()
      if (workspace.data) show((v) => (v ? null : "search"))
    }
    window.addEventListener("hashchange", sync)
    document.addEventListener("keydown", keydown)
    return () => {
      window.removeEventListener("hashchange", sync)
      document.removeEventListener("keydown", keydown)
    }
  }, [workspace.data])
  const failure = (!workspace.data && workspace.error) || (!starting && !room && selected.error)
  const retry = () => {
    void workspace.refetch()
    if (!starting) void selected.refetch()
  }
  function start() {
    if (starting) document.querySelector<HTMLTextAreaElement>(".starter textarea")?.focus()
    else select("new")
  }
  const search = () => show("search")
  const manage = () => show("manage")
  function bar(views?: ReactNode) {
    if (!compact && !views) return null
    return (
      <header className="mast">
        {compact && starting ? (
          <>
            <Logo />
            <Harnesses agents={agents} compact />
            <button type="button" disabled={!workspace.data} onClick={search}>
              <Icon name="search" size={17} />
              搜索会话
            </button>
          </>
        ) : (
          <>
            {compact && (
              <button className="switch-room" type="button" disabled={!workspace.data} onClick={search}>
                <Icon name="sidebar" size={18} />
                会话
              </button>
            )}
            <span className="room-title" title={title}>
              {title}
            </span>
            {views}
            {compact && <Harnesses agents={agents} compact />}
            {compact && <Tool name="write" label="新讨论" onClick={start} />}
          </>
        )}
      </header>
    )
  }
  return (
    <div className="app">
      {!compact && (
        <Sidebar
          agents={agents}
          workspace={workspace.data}
          failed={!!workspace.error}
          current={key}
          select={select}
          start={start}
          search={search}
          manage={manage}
        />
      )}
      <div className="workspace">
        {(!room || failure) && bar()}
        {online === false && (
          <div className="offline" role="alert">
            本机连接已断开，正在重新连接…
          </div>
        )}
        {failure ? (
          <main className="centered">
            <h1>暂时无法打开讨论</h1>
            <Retry message={failure.message} retry={retry} />
          </main>
        ) : !workspace.data || (!starting && !room) ? (
          <Loading />
        ) : starting && !agents.length ? (
          <main className="centered">
            <h1>暂无可用助手</h1>
            <p>请先在本机配置中启用助手。</p>
            <button className="secondary" type="button" onClick={retry}>
              重新检查
            </button>
          </main>
        ) : (
          <Conversation
            key={key}
            bar={bar}
            agents={agents}
            room={room}
            offline={online === false}
            warning={workspace.error?.message ?? selected.error?.message}
            {...drafts}
          />
        )}
        {compact && starting && workspace.data && (
          <nav className="home-history" aria-label="会话导航">
            <Recents workspace={workspace.data} compact current={key} select={select} manage={manage} />
          </nav>
        )}
      </div>
      {recent && workspace.data && (
        <History
          workspace={workspace.data}
          current={key}
          select={select}
          manage={recent === "manage"}
          close={() => show(null)}
        />
      )}
    </div>
  )
}
