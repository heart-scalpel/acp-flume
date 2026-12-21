import { useState } from "react"
import { useCatalog, useSetLevel } from "./api"
import type { Agent, HarnessCatalog, ModelState, Preset, Strength } from "./contract"
import { AgentIcon, Icon, Modal, nameOf, Tool } from "./ui"

const levels: Strength[] = ["fast", "balanced", "deep"]
const labels: Record<Strength, string> = { fast: "L1 快速", balanced: "L2 均衡", deep: "L3 深度" }

function modelName(state: ModelState) {
  const name = state.model_name || state.model
  if (!name) return "模型未报告"
  if (state.model?.startsWith("gpt-") && /^\d/.test(name)) return `GPT-${name}`
  return name.replace(/ · routing group$/, "")
}

function effort(state: ModelState) {
  return state.reasoning_effort === "default" ? "原生默认" : state.reasoning_effort || "深度未报告"
}

function describe(state: ModelState) {
  return `${modelName(state)} · ${effort(state)}`
}

function details(state: ModelState) {
  return [state.model_name, state.model, state.reasoning_effort].filter(Boolean).join(" · ")
}

function matches(preset: Preset, state: ModelState) {
  return preset.model === state.model && preset.reasoning_effort === state.reasoning_effort
}

function outdated(agent: Agent, catalog?: HarnessCatalog) {
  const saved = agent.preset
  return !!(saved && catalog && !catalog.choices.some((p) => p.level === saved.level && matches(saved, p)))
}

function Meter({ level }: { level: Strength }) {
  return (
    <span className="level-meter" data-level={level} aria-hidden="true">
      <i />
      <i />
      <i />
    </span>
  )
}

export function ModelReceipt({
  actual,
  preset,
  running,
}: {
  actual: ModelState | null
  preset: Preset | null
  running: boolean
}) {
  if (!actual) {
    return running && preset ? <div className="model-receipt">{labels[preset.level]} · 待确认</div> : null
  }
  const changed = preset && !matches(preset, actual)
  return (
    <div className="model-receipt" title={`助手回报 · ${details(actual)}`}>
      {actual.level && <span>{labels[actual.level]}</span>}
      {describe(actual)}
      {changed && <strong className="danger">与所选档位不符</strong>}
    </div>
  )
}

function HarnessRow({ agent, open, collapsed }: { agent: Agent; open: () => void; collapsed: boolean }) {
  const { data, error } = useCatalog(agent.name)
  const value = agent.preset ?? data?.native
  const level = value?.level
  const name = nameOf(agent.name)
  const invalid = outdated(agent, data)
  const label = invalid ? "待更新" : level ? labels[level] : "原生"
  const status = error ? "读取失败，点击重试" : value ? describe(value) : "正在读取模型…"
  return (
    <button
      type="button"
      className="harness-row"
      aria-label={`${name} 默认强度`}
      aria-haspopup="dialog"
      title={`${name} · ${label} · ${value ? details(value) : status}`}
      onClick={open}
    >
      <AgentIcon agent={agent.name} size={19} />
      {!collapsed && (
        <>
          <span className="harness-name">{name}</span>
          <span className={invalid ? "level-label danger" : "level-label"}>
            {level && !invalid ? <Meter level={level} /> : data?.locked && <Icon name="lock" size={13} />}
            {label}
          </span>
          <span className={error ? "harness-model danger" : "harness-model"}>{status}</span>
        </>
      )}
    </button>
  )
}

function LevelPicker({ agent }: { agent: Agent }) {
  const catalog = useCatalog(agent.name)
  const save = useSetLevel(agent.name)
  const { data, error } = catalog
  const current = agent.preset?.level ?? null
  const stale = outdated(agent, data)
  const busy = save.isPending || catalog.isFetching
  function choice(level: Strength | null, state?: ModelState) {
    const selected = current === level && (!stale || !level)
    const unavailable = !!level && (!state || !!error || !!data?.locked)
    const desc = state ? describe(state) : catalog.isPending ? "正在核对…" : level ? "不可用" : "沿用助手配置"
    return (
      <button
        key={level ?? "native"}
        type="button"
        className="level-choice"
        disabled={unavailable || save.isPending || (!!level && catalog.isFetching)}
        aria-pressed={selected}
        title={state ? details(state) : (data?.locked ?? desc)}
        onClick={() => {
          if (!selected) save.mutate({ catalog_id: data?.id ?? null, previous: current, level })
        }}
      >
        <span className="level-name">
          {level ? <Meter level={level} /> : <Icon name="restore" size={16} />}
          {level ? labels[level] : "原生"}
        </span>
        <span className="level-detail">{desc}</span>
        {save.isPending && save.variables.level === level ? (
          <span className="spinner" />
        ) : selected ? (
          <Icon name="check" size={17} />
        ) : (
          unavailable && !catalog.isPending && <Icon name="lock" size={14} />
        )}
      </button>
    )
  }
  const value = agent.preset ?? data?.native
  return (
    <div className="level-options">
      <div className="level-description">
        <span>默认强度</span>
        <span>模型 · 思考深度</span>
        {catalog.isFetching ? (
          <span className="spinner" role="status" aria-label="正在读取模型" />
        ) : (
          <Tool
            name="retry"
            label="重新检测模型和思考深度"
            size={15}
            disabled={busy}
            onClick={() => {
              save.reset()
              void catalog.refetch()
            }}
          />
        )}
      </div>
      <fieldset aria-label={`${nameOf(agent.name)} 强度档位`} aria-busy={busy}>
        {choice(null, data?.native)}
        {levels.map((level) =>
          choice(
            level,
            data?.choices.find((p) => p.level === level),
          ),
        )}
      </fieldset>
      {value?.model && (
        <p className="level-id">
          模型 ID <code>{value.model}</code>
        </p>
      )}
      {data?.locked && (
        <p className="level-reason">
          <Icon name="lock" size={14} />
          {data.locked}
        </p>
      )}
      {data && !data.locked && data.choices.length < levels.length && (
        <p className="level-reason">助手未确认的模型与思考深度组合不可选。</p>
      )}
      {stale && (
        <p className="problem" role="alert">
          已保存的档位当前不可用，请重新选择或恢复原生。
        </p>
      )}
      {error && (
        <p role="alert" className="problem">
          {error.message}
          <button type="button" onClick={() => void catalog.refetch()} disabled={busy}>
            重试
          </button>
        </p>
      )}
      {save.error && (
        <p role="alert" className="problem">
          {save.error.message}
        </p>
      )}
      <div className="level-note">
        <p role="status">
          {save.isPending
            ? "正在保存…"
            : save.isSuccess
              ? "已保存。下次调用生效，进行中的任务不变。"
              : "Web 和 Codex 技能共用。下次调用生效。"}
        </p>
        {agent.name === "codex" && <p>仅影响独立的 Codex 助手。当前聊天与讨论综合沿用原生设置。</p>}
      </div>
    </div>
  )
}

export function Harnesses({
  agents,
  compact = false,
  collapsed = false,
}: {
  agents: Agent[]
  compact?: boolean
  collapsed?: boolean
}) {
  const [selected, select] = useState<string>()
  const active = agents.find((a) => a.name === selected)
  if (!agents.length) return null
  return (
    <>
      {compact ? (
        <button
          type="button"
          className="strength-trigger"
          aria-haspopup="dialog"
          aria-label="助手强度"
          onClick={() => select(agents[0]?.name)}
        >
          <Icon name="strength" size={16} />
          <span>强度</span>
        </button>
      ) : (
        <section className="harnesses" aria-label="助手强度">
          {!collapsed && (
            <div className="group-heading">
              <h2>助手强度</h2>
              <span>下次调用</span>
            </div>
          )}
          {agents.map((a) => (
            <HarnessRow key={a.name} agent={a} open={() => select(a.name)} collapsed={collapsed} />
          ))}
        </section>
      )}
      {active && (
        <Modal title="助手强度" kind="level-dialog" close={() => select(undefined)}>
          <fieldset className="level-agents" aria-label="选择助手">
            {agents.map((a) => (
              <button type="button" key={a.name} aria-pressed={a === active} onClick={() => select(a.name)}>
                <AgentIcon agent={a.name} size={17} />
                {nameOf(a.name)}
              </button>
            ))}
          </fieldset>
          <LevelPicker key={active.name} agent={active} />
        </Modal>
      )}
    </>
  )
}
