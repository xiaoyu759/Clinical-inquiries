"""CLI：对 ``POST /api/v1/query`` 做一次真实的 SSE 端到端验证。

为什么不用 curl：PowerShell 5.1 调 native 命令时有两个坑——

1. 参数里的双引号会被吞掉，``-d '{"query":"..."}'`` 到 curl 手上已变成 ``{query:...}``，
   后端报 ``JSON decode error``；
2. 控制台默认代码页是 GBK(936)，中文会按 GBK 字节发出，后端按 UTF-8 解码必然失败。

本脚本用 ``httpx`` 直接发请求，不经过 shell，因此不受引号与代码页影响，
同时把帧按到达时间打印出来，可以肉眼确认「是流式，不是最后一次性吐出」。

用法::

    # 默认打 http://127.0.0.1:8010/api/v1/query
    python -m app.scripts.sse_probe "统计心内科上个月的门诊量"

    # 指定地址 / request_id / 读超时
    python -m app.scripts.sse_probe --url http://127.0.0.1:8000/api/v1/query ^
        --request-id demo-001 --timeout 180 "统计心内科上个月的门诊量"

    # 只看原始帧，不做解析与契约自检
    python -m app.scripts.sse_probe --raw "统计心内科上个月的门诊量"

退出码：0 = 收到 result 且契约自检通过；1 = 收到 error 帧或契约违例；2 = HTTP/网络错误。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
import unicodedata
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

import httpx

DEFAULT_URL = "http://127.0.0.1:8010/api/v1/query"

#: progress.status -> 单行前缀，方便扫一眼看出流程走到哪
_STATUS_MARK = {
    "started": "..",
    "succeeded": "ok",
    "retrying": "re",
    "failed": "!!",
}

#: 关心的响应头：验证「关缓冲」的设置是否真的下发到客户端
_WATCH_HEADERS = ("content-type", "cache-control", "x-accel-buffering", "x-request-id")


@dataclass(slots=True)
class Frame:
    """一个 SSE 事件块。``at`` 是相对请求发出时刻的秒数。"""

    event: str
    data: str
    at: float

    def json(self) -> dict[str, Any]:
        try:
            payload = json.loads(self.data)
        except json.JSONDecodeError:
            return {}
        return payload if isinstance(payload, dict) else {}


@dataclass(slots=True)
class Verdict:
    """契约自检结果。"""

    request_ids: set[str] = field(default_factory=set)
    terminal: list[str] = field(default_factory=list)
    first_event: str | None = None
    progress_count: int = 0

    def note(self, frame: Frame) -> None:
        """登记一帧。``--raw`` 与解析模式共用，保证退出码判断一致。"""
        request_id = frame.json().get("request_id")
        if request_id:
            self.request_ids.add(str(request_id))
        if self.first_event is None:
            self.first_event = frame.event
        if frame.event == "progress":
            self.progress_count += 1
        elif frame.event in ("result", "error"):
            self.terminal.append(frame.event)

    def problems(self) -> list[str]:
        issues: list[str] = []
        if not self.progress_count:
            issues.append("没有任何 progress 帧")
        if self.first_event not in (None, "progress"):
            issues.append(f"首个事件应为 progress，实际为 {self.first_event}")
        if len(self.terminal) != 1:
            issues.append(f"终态帧应恰好 1 条，实际 {len(self.terminal)} 条：{self.terminal}")
        if len(self.request_ids) > 1:
            issues.append(f"多帧 request_id 不一致：{sorted(self.request_ids)}")
        return issues


def _display_width(text: str) -> int:
    """终端显示宽度：CJK 字符算 2 列，否则表格会歪。"""
    return sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in text)


def _pad(text: str, width: int, *, right: bool = False) -> str:
    gap = " " * max(0, width - _display_width(text))
    return gap + text if right else text + gap


async def _iter_frames(response: httpx.Response, started: float) -> AsyncIterator[Frame]:
    """按 SSE 规范拆帧：空行分隔，忽略 ``:`` 开头的心跳/注释。"""
    event = ""
    data: list[str] = []
    async for line in response.aiter_lines():
        if line == "":
            if event or data:
                yield Frame(event or "message", "\n".join(data), time.monotonic() - started)
            event, data = "", []
            continue
        if line.startswith(":"):
            print(f"[+{time.monotonic() - started:6.2f}s]    heartbeat {line[1:].strip()}")
            continue
        name, _, value = line.partition(":")
        value = value[1:] if value.startswith(" ") else value
        if name == "event":
            event = value
        elif name == "data":
            data.append(value)
    if event or data:  # 末尾没有空行的半帧，也交出去
        yield Frame(event or "message", "\n".join(data), time.monotonic() - started)


def _print_progress(frame: Frame) -> None:
    payload = frame.json()
    status = str(payload.get("status", "?"))
    node = str(payload.get("node", "?"))
    mark = _STATUS_MARK.get(status, "--")
    message = str(payload.get("message", ""))
    print(f"[+{frame.at:6.2f}s] {mark} {node:<16} {status:<9} {message}")


def _print_result(frame: Frame) -> None:
    payload = frame.json()
    result = payload.get("result") or {}
    columns = [str(col) for col in result.get("columns") or []]
    rows = list(result.get("rows") or [])
    print(
        f"[+{frame.at:6.2f}s] ok result  {result.get('row_count', len(rows))} 行"
        f"（truncated={result.get('truncated')}）"
    )

    for warning in payload.get("warnings") or []:
        print(f"    [warning] {warning}")

    if not columns:
        print("    (无列信息)")
        return
    cells = [["" if row.get(col) is None else str(row.get(col)) for col in columns] for row in rows]
    widths = [
        max(_display_width(columns[idx]), *(_display_width(row[idx]) for row in cells), 0)
        for idx in range(len(columns))
    ]
    print("    " + " | ".join(_pad(col, widths[idx]) for idx, col in enumerate(columns)))
    print("    " + "-+-".join("-" * width for width in widths))
    for row in cells[:20]:
        print("    " + " | ".join(_pad(cell, widths[idx]) for idx, cell in enumerate(row)))
    if len(cells) > 20:
        print(f"    ... 其余 {len(cells) - 20} 行省略")


def _print_error(frame: Frame) -> None:
    payload = frame.json()
    print(f"[+{frame.at:6.2f}s] !! error   code={payload.get('code')} node={payload.get('node')}")
    print(f"    message: {payload.get('message')}")


async def probe(*, url: str, question: str, request_id: str, read_timeout: float, raw: bool) -> int:
    started = time.monotonic()
    verdict = Verdict()

    timeout_cfg = httpx.Timeout(connect=10.0, read=read_timeout, write=10.0, pool=10.0)
    headers = {"Content-Type": "application/json", "X-Request-ID": request_id}

    async with httpx.AsyncClient(timeout=timeout_cfg) as client:
        try:
            async with client.stream(
                "POST", url, json={"query": question}, headers=headers
            ) as response:
                if response.status_code != 200:
                    body = (await response.aread()).decode("utf-8", "replace")
                    print(f"HTTP {response.status_code} {response.reason_phrase}")
                    print(body[:800])
                    return 2

                head_cost = time.monotonic() - started
                print(f"HTTP {response.status_code}  ({head_cost:.2f}s 收到响应头)")
                for name in _WATCH_HEADERS:
                    value = response.headers.get(name)
                    if value:
                        print(f"    {name}: {value}")
                print("-" * 78)

                async for frame in _iter_frames(response, started):
                    verdict.note(frame)  # 两种模式都登记，退出码口径一致

                    if raw:
                        print(f"[+{frame.at:6.2f}s] event: {frame.event}")
                        print(f"           data: {frame.data}")
                        continue

                    if frame.event == "progress":
                        _print_progress(frame)
                    elif frame.event == "result":
                        _print_result(frame)
                    elif frame.event == "error":
                        _print_error(frame)
                    else:
                        print(f"[+{frame.at:6.2f}s] ? 未知事件 {frame.event}: {frame.data[:120]}")
        except httpx.TimeoutException as exc:
            print(f"读超时（{read_timeout:.0f}s）：{exc}")
            return 2
        except httpx.HTTPError as exc:
            print(f"HTTP/网络错误：{type(exc).__name__}: {exc}")
            print("  服务没起来？先跑： python -m uvicorn main:app --host 127.0.0.1 --port 8010")
            return 2

    elapsed = time.monotonic() - started
    print("-" * 78)
    print(f"总耗时 {elapsed:.2f}s  progress={verdict.progress_count} 终态={verdict.terminal}")

    if raw:
        return 0 if verdict.terminal == ["result"] else 1

    issues = verdict.problems()
    if issues:
        for issue in issues:
            print(f"  [契约违例] {issue}")
    else:
        print(
            f"  契约自检通过：首个 progress → {verdict.progress_count} 条 progress → "
            f"终态 {verdict.terminal[0]}，request_id 一致（{request_id}）"
        )

    if verdict.terminal == ["error"]:
        return 1
    if issues or verdict.terminal != ["result"]:
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="对问数接口做一次真实的 SSE 端到端验证（绕过 PowerShell 引号/编码坑）"
    )
    parser.add_argument("question", help="自然语言问题")
    parser.add_argument("--url", default=DEFAULT_URL, help=f"接口地址，默认 {DEFAULT_URL}")
    parser.add_argument("--request-id", default=None, help="指定 request_id，默认随机生成")
    parser.add_argument("--timeout", type=float, default=180.0, help="读超时秒数，默认 180")
    parser.add_argument("--raw", action="store_true", help="只打印原始帧，不做解析与自检")
    args = parser.parse_args(argv)

    request_id = args.request_id or uuid4().hex
    try:
        return asyncio.run(
            probe(
                url=args.url,
                question=args.question,
                request_id=request_id,
                read_timeout=args.timeout,
                raw=args.raw,
            )
        )
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
