"""Offline embeddings and local reports for a single authorized project."""

import asyncio
import hashlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from pydantic import Field, TypeAdapter

from .clustering import Evidence, Group, Selection, Similarities, cluster, fetch
from .workspace import Workspace

REPORTS = Path(__file__).resolve().parents[1] / ".local" / "clusters"
_VOLUME = "consumer-insights_modelcache"
_IMAGE = "consumer-insights:local"
_EVIDENCE = TypeAdapter(list[Evidence])

# This runs in the workspace's existing image. Only the two text columns cross stdin.
_EMBED = """
import json, sys
import numpy as np
from obsei.llm.embed import LocalEmbedder

summaries, quotes = json.load(sys.stdin)
encoder = LocalEmbedder(offline=True, cache_dir="/models")
def cosine(texts):
    vectors = np.asarray(encoder.embed(texts))
    return vectors @ vectors.T
scores = 0.65 * cosine(summaries) + 0.35 * cosine(quotes)
json.dump({"model": encoder.model, "scores": scores.clip(-1, 1).round(6).tolist()}, sys.stdout, allow_nan=False)
"""


class Job(Workspace):
    threshold: float = Field(gt=0, le=1, allow_inf_nan=False)


async def _docker(*args: str, data: bytes = b"") -> bytes:
    proc = await asyncio.create_subprocess_exec(
        "docker",
        *args,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        env={k: v for k, v in os.environ.items() if k in {"HOME", "PATH", "USER"}},
    )
    try:
        out, _ = await proc.communicate(data)
    finally:
        if proc.returncode is None:
            proc.terminate()
            await proc.wait()
    if proc.returncode:
        raise RuntimeError("Check the local image, model cache and Docker daemon")
    return out


async def embed(records: list[Evidence]) -> Similarities:
    if not records:
        return Similarities(model="unused", scores=[])
    await _docker("volume", "inspect", _VOLUME)
    data = TypeAdapter(list[list[str]]).dump_json([[r.summary for r in records], [r.quote for r in records]])
    raw = await _docker(
        "run",
        "--rm",
        "--init",
        "--pull=never",
        "--network=none",
        "--read-only",
        "--tmpfs",
        "/tmp",
        "--memory=1600m",
        "--cpus=3",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges:true",
        "--mount",
        f"type=volume,src={_VOLUME},dst=/models,readonly",
        "--entrypoint",
        "python",
        "-i",
        _IMAGE,
        "-B",
        "-c",
        _EMBED,
        data=data,
    )
    return Similarities.model_validate_json(raw)


def _markdown(job: Job, selection: Selection, repeated: list[Group], singles: list[Evidence], model: str) -> str:
    lines = [
        f"# 项目 {job.project_id} · 消费者困难聚类",
        "",
        f"项目可见反馈 {selection.collection.total} 条，去重后有痛点证据 {selection.count} 条。"
        f"其中 {selection.count - len(singles)} 条组成 {len(repeated)} 个候选组，{len(singles)} 条单列。",
        "",
        f"模型 `{model}`。具体困难占 65%，原句占 35%。组内每对反馈的加权余弦相似度均不低于 {job.threshold:g}。",
        "代表记录为组内平均相似度最高的反馈。它仅供定位，组内细节和原句见同目录的 `clusters.json`。",
        "",
        "## 重复出现的困难",
        "",
        "| 组 | 条数 | 渠道数 | 最低相似度 | 代表记录 | 全部编号 |",
        "|---:|---:|---:|---:|---|---|",
    ]
    for i, group in enumerate(repeated, 1):
        rows = group.members
        representative = next(r for r in rows if r.id == group.representative_id)
        ids = "、".join(str(r.id) for r in rows)
        lines.append(
            f"| {i} | {len(rows)} | {len({r.channel for r in rows})} | {group.min_similarity:.3f} "
            f"| {_label(representative)} | {ids} |"
        )
    lines.extend(["", "## 单条反馈", ""])
    lines.extend(f"- {_label(r)}" for r in singles)
    return "\n".join(lines) + "\n"


def _label(record: Evidence) -> str:
    text = " ".join(record.summary.split()).replace("|", "｜").replace("`", "｀")
    return f"{record.id} · `{text}`"


def save(job: Job, selection: Selection, records: list[Evidence], matrix: Similarities, root: Path) -> str:
    groups = cluster(records, matrix, job.threshold)
    repeated = [g for g in groups if len(g.members) > 1]
    singles = [g.members[0] for g in groups if len(g.members) == 1]
    summary = {
        "project": job.project_id,
        "total": selection.collection.total,
        "eligible": selection.count,
        "clusters": len(repeated),
        "singletons": len(singles),
        "threshold": job.threshold,
        "input_sha256": hashlib.sha256(_EVIDENCE.dump_json(records)).hexdigest(),
    }
    report = {
        "summary": summary,
        "model": matrix.model,
        "linkage": "complete",
        "clusters": [g.model_dump(mode="json") for g in repeated],
        "singletons": _EVIDENCE.dump_python(singles, mode="json"),
    }
    details = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    markdown = _markdown(job, selection, repeated, singles, matrix.model)
    digest = hashlib.sha256((details + markdown).encode()).hexdigest()[:16]
    name = f"project-{job.project_id}-{digest}"
    root.mkdir(parents=True, mode=0o700, exist_ok=True)
    # Publish both files together. Identical retries reuse the same immutable result.
    with TemporaryDirectory(dir=root, prefix=".pending-") as temp:
        stage = Path(temp)
        files = {"clusters.json": details, "report.md": markdown}
        for filename, content in files.items():
            (stage / filename).write_text(content, encoding="utf-8")
            (stage / filename).chmod(0o600)
        try:
            stage.rename(root / name)
        except OSError:
            if not all((root / name / f).read_text(encoding="utf-8") == value for f, value in files.items()):
                raise
    return json.dumps({**summary, "report": f".local/clusters/{name}/report.md"}, ensure_ascii=False)


async def run(job: Job) -> str:
    selection, records = await fetch(job)
    matrix = await embed(records)
    return await asyncio.to_thread(save, job, selection, records, matrix, REPORTS)
