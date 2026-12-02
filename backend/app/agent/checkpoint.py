"""在冻结的会话 LONGTEXT 中存储 LangGraph 快照、待提交写入和审批信封。"""

import base64
import json
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import (
    WRITES_IDX_MAP,
    BaseCheckpointSaver,
    ChannelVersions,
    Checkpoint,
    CheckpointMetadata,
    CheckpointTuple,
)
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.db.models import AgentSession


def read_record(session: AgentSession) -> dict:
    """读取会话信封；尚未启动过图的历史会话返回空记录。"""
    return json.loads(session.checkpoint_json or "{}")


def write_record(session: AgentSession, record: dict) -> None:
    """保留同一行内不属于本次更新的断点和业务状态。"""
    session.checkpoint_json = json.dumps(
        record,
        ensure_ascii=False,
        separators=(",", ":"),
    )


def thread_config(session_id: str) -> RunnableConfig:
    """使用业务会话 ID 作为 LangGraph thread_id。"""
    return {"configurable": {"thread_id": session_id, "checkpoint_ns": ""}, "recursion_limit": 80}


class MySQLCheckpointSaver(BaseCheckpointSaver):
    """按行锁原子保存根图最新断点；不依赖进程内缓存或 pickle。"""

    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        super().__init__()
        self.sessions = sessions

    def _pack(self, value: Any) -> list[str]:
        kind, data = self.serde.dumps_typed(value)
        return [kind, base64.b64encode(data).decode("ascii")]

    def _unpack(self, value: list[str]) -> Any:
        return self.serde.loads_typed((value[0], base64.b64decode(value[1], validate=True)))

    @asynccontextmanager
    async def _edit(self, config: RunnableConfig) -> AsyncIterator[dict]:
        async with self.sessions.begin() as db:
            session = await db.get(
                AgentSession,
                config["configurable"]["thread_id"],
                with_for_update=True,
            )
            record = read_record(session)
            yield record
            write_record(session, record)

    async def aget_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        """恢复通道值和 interrupt 待写项，使新进程能够 Command(resume=...)。"""
        fields = config["configurable"]
        async with self.sessions() as db:
            row = await db.get(AgentSession, fields["thread_id"])
            record = read_record(row) if row else {}
        key = fields.get("checkpoint_id") or record.get("latest")
        entry = record.get("snapshots", {}).get(key, {})
        if "checkpoint" not in entry:
            return None
        fields = {"thread_id": fields["thread_id"], "checkpoint_ns": "", "checkpoint_id": key}
        writes = sorted(
            entry.get("writes", {}).values(), key=lambda item: (item[0], item[1], item[2])
        )
        return CheckpointTuple(
            config={"configurable": fields},
            checkpoint=self._unpack(entry["checkpoint"]),
            metadata=entry["metadata"],
            pending_writes=[
                (task_id, channel, self._unpack(value)) for _, task_id, _, channel, value in writes
            ],
        )

    async def aput(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        """每个同步持久化边界保存完整通道值，并保留相邻快照接收在途 writes。"""
        key = checkpoint["id"]
        async with self._edit(config) as record:
            snapshots = record.setdefault("snapshots", {})
            entry = snapshots.setdefault(key, {})
            entry.update(checkpoint=self._pack(checkpoint), metadata=metadata)
            record["latest"] = key
            for old in sorted(snapshots)[:-2]:
                del snapshots[old]
        return {"configurable": {**config["configurable"], "checkpoint_id": key}}

    async def aput_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        """按 task_id 与 SDK 保留的序号幂等记录 interrupt、resume 和普通写入。"""
        key = config["configurable"]["checkpoint_id"]
        async with self._edit(config) as record:
            entry = record.setdefault("snapshots", {}).setdefault(key, {})
            saved = entry.setdefault("writes", {})
            for index, (channel, value) in enumerate(writes):
                slot = WRITES_IDX_MAP.get(channel, index)
                identity = f"{task_id}/{slot}"
                if slot < 0 or identity not in saved:
                    saved[identity] = [task_path, task_id, slot, channel, self._pack(value)]
