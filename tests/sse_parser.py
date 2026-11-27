"""SSE 文本解析（测试专用）。

把一条完整的事件流拆回 ``[{"event": "progress", "data": {...}}]``，忽略心跳注释帧
（``: ping``）与空块。解析比断言字符串更耐改：帧格式微调不影响事件顺序断言。
"""

from __future__ import annotations

import json
from typing import Any

__all__ = ["heartbeat_count", "parse_sse"]


def parse_sse(text: str) -> list[dict[str, Any]]:
    """解析 SSE 文本；``data`` 部分按 JSON 反序列化。"""
    events: list[dict[str, Any]] = []
    for block in text.split("\n\n"):
        lines = [line for line in block.splitlines() if line.strip()]
        if not lines or lines[0].startswith(":"):
            continue  # 心跳/注释帧

        event: dict[str, Any] = {}
        data_lines: list[str] = []
        for line in lines:
            if line.startswith("event: "):
                event["event"] = line[len("event: ") :]
            elif line.startswith("data: "):
                data_lines.append(line[len("data: ") :])
            elif line.startswith("id: "):
                event["id"] = line[len("id: ") :]
        event["data"] = json.loads("\n".join(data_lines))
        events.append(event)
    return events


def heartbeat_count(text: str) -> int:
    """心跳注释帧数量（``sse_heartbeat`` 产出的 ``: ping``）。"""
    return sum(1 for block in text.split("\n\n") if block.strip().startswith(":"))
