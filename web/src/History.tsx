import { useLayoutEffect, useRef, useState } from "react"
import { useArchive, useSetArchive } from "./api"
import type { Agent, HistoryRef, Summary, TopicInfo, Workspace } from "./contract"
import { topicBusy, topicState } from "./discussionState"
import { Harnesses } from "./Levels"
import { AgentIcon, age, Icon, Logo, Modal, nameOf, Retry, Tool } from "./ui"

type Entry = Summary | TopicInfo
type Navigation = {
  current: string
  select: (id: string) => void
}
type ListProps = Navigation & { workspace: Workspace }

function recentEntries({ sessions, topics }: Workspace) {
  return [...sessions, ...topics].sort((a, b) => b.updated_at - a.updated_at)
}

function address(row: Entry) {
  return "members" in row ? `topic/${row.id}` : row.id
}

function attributes(row: Entry) {
  if ("members" in row)
    return {
      state: topicState(row),
      busy: topicBusy(row),
      problem: Boolean(row.error) || ["failed", "unknown", "empty"].includes(row.state),
    }
  return { state: nameOf(row.agent), busy: row.status === "running", problem: row.status === "failed" }
}

function EntryRow({
  row,
  current,
  select,
  chosen,
  point,
  checked,
  disabled,
}: Navigation & { row: Entry; chosen?: boolean; point?: () => void; checked?: boolean; disabled?: boolean }) {
  const id = address(row)
  const { state, busy, problem } = attributes(row)
  const group = "members" in row
  const participants = group ? row.members.map(nameOf).join("、") : state
  const title = `${row.title} · ${participants}${group ? ` · ${state}` : ""}`
  const content = (
    <>
      {group ? <Icon name="discuss" size={17} /> : <AgentIcon agent={row.agent} size={17} />}
      <span className="row-text">
        <span className="row-title">{row.title}</span>
        <span className="row-info">
          {group && "多人讨论 · "}
          <span className={problem && group ? "danger" : undefined}>{state}</span>
          {" · "}
          <time dateTime={new Date(row.updated_at).toISOString()}>{age(row.updated_at)}</time>
          {problem && !group && <span className="danger"> · 回复失败</span>}
        </span>
      </span>
      {busy && <span className="spinner" role="status" aria-label={group ? state : "正在回复"} />}
    </>
  )
  if (checked !== undefined) {
    return (
      <label className="session-row pick-row" title={title} data-chosen={chosen} onPointerMove={point}>
        <input type="checkbox" checked={checked} disabled={disabled} onChange={() => select(id)} />
        {content}
      </label>
    )
  }
  return (
    <button
      type="button"
      className="session-row"
      title={title}
      data-chosen={chosen}
      aria-current={id === current ? "page" : undefined}
      onPointerMove={point}
      onFocus={point}
      onClick={() => select(id)}
    >
      {content}
    </button>
  )
}

export function Recents({
  workspace,
  compact,
  manage,
  ...navigation
}: ListProps & { compact: boolean; manage: () => void }) {
  const list = useRef<HTMLDivElement>(null)
  const [expanded, expand] = useState(false)
  const entries = recentEntries(workspace)
  const { current } = navigation
  const limit = 5
  const truncate = compact && entries.length > limit
  useLayoutEffect(() => {
    const node = list.current
    if (!node || compact) return
    if (current === "new") node.scrollTop = 0
    else node.querySelector('[aria-current="page"]')?.scrollIntoView({ block: "nearest" })
  }, [current, compact])
  return (
    <section className="recent-group" aria-label="最近会话">
      <div className="group-heading">
        <h2>最近会话</h2>
        {!truncate && entries.length > 0 && <span>{entries.length}</span>}
        {truncate && (
          <button
            type="button"
            aria-label={expanded ? "收起最近会话" : "展开全部会话"}
            aria-expanded={expanded}
            onClick={() => expand(!expanded)}
          >
            {expanded ? "收起" : `全部 ${entries.length}`}
            <Icon name="down" size={14} />
          </button>
        )}
        <button type="button" aria-label="管理会话" title="批量归档或恢复会话" onClick={manage}>
          <Icon name="archive" size={14} />
          管理
        </button>
      </div>
      <div className="recents" ref={list}>
        {!entries.length && (
          <p className="no-history">发送消息开始新会话，或在「管理」中查看已归档的会话。</p>
        )}
        {(truncate && !expanded ? entries.slice(0, limit) : entries).map((row) => (
          <EntryRow key={address(row)} row={row} {...navigation} />
        ))}
      </div>
    </section>
  )
}

type Controls = { start: () => void; search: () => void; manage: () => void }

export function Sidebar({
  workspace,
  agents,
  failed,
  search,
  start,
  manage,
  ...navigation
}: Navigation & Controls & { workspace?: Workspace; agents: Agent[]; failed: boolean }) {
  const [collapsed, collapse] = useState(false)
  return (
    <nav className="sidebar" aria-label="会话导航" data-collapsed={collapsed}>
      <div className="brand-row">
        {!collapsed && <Logo />}
        <Tool
          name="sidebar"
          label={collapsed ? "展开会话列表" : "收起会话列表"}
          aria-expanded={!collapsed}
          onClick={() => collapse(!collapsed)}
        />
      </div>
      <div className="rail-actions">
        <button type="button" aria-label="新讨论" title="新讨论" onClick={start}>
          <Icon name="write" size={17} />
          {!collapsed && "新讨论"}
        </button>
        <button
          type="button"
          aria-label="搜索会话"
          title="搜索会话 (⌘ K)"
          disabled={!workspace}
          onClick={search}
        >
          <Icon name="search" size={17} />
          {!collapsed && (
            <>
              搜索会话<kbd>⌘ K</kbd>
            </>
          )}
        </button>
      </div>
      {!collapsed &&
        (workspace ? (
          <Recents workspace={workspace} compact={false} manage={manage} {...navigation} />
        ) : failed ? (
          <p className="no-history">会话列表加载失败</p>
        ) : (
          <div className="history-loading" role="status" aria-label="正在加载会话列表">
            <span className="spinner" />
          </div>
        ))}
      <Harnesses agents={agents} collapsed={collapsed} />
    </nav>
  )
}

export function History({
  workspace,
  current,
  select,
  close,
  manage,
}: ListProps & { close: () => void; manage: boolean }) {
  const [needle, setNeedle] = useState("")
  const [cursor, choose] = useState(0)
  const [archived, setArchived] = useState(false)
  const [picked, setPicked] = useState<Set<string> | null>(manage ? new Set() : null)
  const archive = useArchive(archived)
  const change = useSetArchive()
  const list = useRef<HTMLDivElement>(null)
  const saved = archive.isSuccess ? archive.data : undefined
  const source = archived ? saved : workspace
  const results = (source ? recentEntries(source) : []).filter((row) => {
    const agents = "members" in row ? [...row.members, "codex", "讨论"] : [row.agent]
    return [row.title, row.id, "members" in row ? "多人讨论" : "单人会话", ...agents, ...agents.map(nameOf)]
      .join(" ")
      .toLowerCase()
      .includes(needle.trim().toLowerCase())
  })
  const selected = results.filter((row) => picked?.has(address(row)))
  const all = results.length > 0 && selected.length === results.length
  const pending = change.isPending
  function filter(value: string) {
    setNeedle(value)
    choose(0)
    if (picked) setPicked(new Set())
    change.reset()
  }
  function activate(id: string) {
    if (!picked) return select(id)
    const next = new Set(picked)
    if (next.has(id)) next.delete(id)
    else next.add(id)
    setPicked(next)
    change.reset()
  }
  function apply() {
    const items = selected.map(
      (row): HistoryRef => ({
        kind: "members" in row ? "topic" : "session",
        id: row.id,
      }),
    )
    change.mutate(
      { items, archived: !archived },
      {
        onSuccess: () => {
          if (!archived && selected.some((row) => address(row) === current)) select("new")
          else close()
        },
      },
    )
  }
  return (
    <Modal title={picked ? "管理会话" : "搜索会话"} kind="history" close={close}>
      <label className="search">
        <Icon name="search" />
        <input
          data-focus={manage ? undefined : ""}
          disabled={pending}
          type="search"
          aria-label="搜索会话"
          placeholder="搜索标题、助手或会话 ID"
          value={needle}
          onChange={(e) => filter(e.target.value)}
          onKeyDown={(e) => {
            if (e.nativeEvent.isComposing || !results.length) return
            const entry = results[cursor]
            if (e.key === "Enter" && entry) {
              e.preventDefault()
              activate(address(entry))
            }
            if (e.key === "ArrowDown" || e.key === "ArrowUp") {
              e.preventDefault()
              const index = (cursor + (e.key === "ArrowDown" ? 1 : -1) + results.length) % results.length
              choose(index)
              list.current?.querySelectorAll(".session-row")[index]?.scrollIntoView({ block: "nearest" })
            }
          }}
        />
        {needle && (
          <Tool
            name="close"
            label="清空搜索"
            disabled={pending}
            size={16}
            onClick={(e) => {
              filter("")
              e.currentTarget.parentElement?.querySelector("input")?.focus()
            }}
          />
        )}
      </label>
      <div className="history-tools">
        {([false, true] as const).map((hidden) => (
          <button
            type="button"
            key={String(hidden)}
            aria-pressed={archived === hidden}
            disabled={pending}
            onClick={() => {
              if (archived === hidden) return
              setArchived(hidden)
              filter("")
            }}
          >
            {hidden ? "已归档" : "最近会话"}
          </button>
        ))}
        <button
          type="button"
          disabled={pending}
          onClick={() => {
            setPicked(picked ? null : new Set())
            change.reset()
          }}
        >
          {picked ? "取消多选" : "多选"}
        </button>
      </div>
      <div className="history-list" ref={list}>
        {results.map((row, i) => (
          <EntryRow
            key={address(row)}
            row={row}
            chosen={i === cursor}
            point={() => choose(i)}
            current={current}
            select={activate}
            checked={picked?.has(address(row))}
            disabled={pending}
          />
        ))}
        {archived && !source && archive.isFetching && (
          <p role="status">
            <span className="spinner" /> 正在加载归档
          </p>
        )}
        {archived && archive.error && !archive.isFetching && (
          <Retry message={archive.error.message} retry={() => void archive.refetch()} />
        )}
        {source && !results.length && (
          <p role="status">
            {needle ? "没找到匹配的会话" : archived ? "还没有已归档的会话" : "暂无最近会话"}
          </p>
        )}
      </div>
      {picked && (
        <>
          {change.error && (
            <div className="archive-error" role="alert">
              {change.error.message}
            </div>
          )}
          <div className="history-footer">
            <label>
              <input
                type="checkbox"
                checked={all}
                ref={(input) => {
                  if (input) input.indeterminate = !all && selected.length > 0
                }}
                disabled={pending || !results.length}
                onChange={() => {
                  setPicked(all ? new Set() : new Set(results.map(address)))
                  change.reset()
                }}
              />
              {needle ? "全选匹配项" : "全选"}
            </label>
            <button type="button" className="primary" disabled={pending || !selected.length} onClick={apply}>
              {pending ? (
                <span className="spinner" />
              ) : (
                <Icon name={archived ? "restore" : "archive"} size={16} />
              )}
              {archived ? "恢复" : "归档"}
              {selected.length > 0 && ` ${selected.length} 项`}
            </button>
          </div>
        </>
      )}
    </Modal>
  )
}
