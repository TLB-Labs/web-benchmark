"""Forward HTTP/1 bytes unchanged and log only paths, statuses and integrity headers."""
import asyncio
import itertools
import json
from collections import deque
from urllib.parse import parse_qsl, urlsplit

CONNECTIONS = itertools.count(1)
LOG_HEADERS = {
    "host", "content-length", "transfer-encoding", "content-encoding", "range",
    "content-range", "content-md5", "x-amz-content-sha256", "x-amz-trailer",
    "x-amz-decoded-content-length", "x-amz-sdk-checksum-algorithm",
}


def selected(headers):
    return {
        name: value for name, value in headers.items()
        if name in LOG_HEADERS or name.startswith("x-amz-checksum-")
    }


def log(connection, direction, **fields):
    print(json.dumps({"connection": connection, "direction": direction, **fields}))


async def send(writer, data):
    writer.write(data)
    await writer.drain()


async def copy_bytes(reader, writer, remaining):
    while remaining:
        data = await reader.read(min(remaining, 65536))
        if not data:
            raise EOFError("peer closed within a message")
        await send(writer, data)
        remaining -= len(data)


async def body(reader, writer, headers):
    if "chunked" in headers.get("transfer-encoding", "").lower():
        while True:
            line = await reader.readuntil(b"\r\n")
            await send(writer, line)
            size = int(line.split(b";", 1)[0], 16)
            if not size:
                while True:
                    trailer = await reader.readuntil(b"\r\n")
                    await send(writer, trailer)
                    if trailer == b"\r\n":
                        return
            await copy_bytes(reader, writer, size + 2)
    elif "content-length" in headers:
        await copy_bytes(reader, writer, int(headers["content-length"]))


async def headers_from(reader):
    first = await reader.readline()
    if not first:
        return None
    lines = [first]
    while (line := await reader.readuntil(b"\r\n")) != b"\r\n":
        lines.append(line)
    headers = dict(line.decode("latin1").split(":", 1) for line in lines[1:])
    return (b"".join(lines) + b"\r\n", first.decode("latin1").strip().split(" ", 2),
            {key.lower(): value.strip() for key, value in headers.items()})


async def requests(source, destination, pending, number):
    while message := await headers_from(source):
        raw, (method, target, _), headers = message
        url = urlsplit(target)
        pending.append((method, url.path))
        log(number, "request", method=method, path=url.path,
            query_keys=sorted({key for key, _ in parse_qsl(url.query, keep_blank_values=True)}),
            headers=selected(headers))
        await send(destination, raw)
        await body(source, destination, headers)


async def responses(source, destination, pending, number):
    while message := await headers_from(source):
        raw, (_, code, _), headers = message
        status = int(code)
        if status >= 200:
            method, path = pending.popleft()
            log(number, "response", method=method, path=path, status=status, headers=selected(headers))
        await send(destination, raw)
        if status >= 200 and method != "HEAD" and status not in (204, 304):
            await body(source, destination, headers)
            if not {"transfer-encoding", "content-length"} & headers.keys():
                while data := await source.read(65536):
                    await send(destination, data)
                return


async def forward(reader, writer):
    number = next(CONNECTIONS)
    upstream = None
    try:
        source, upstream = await asyncio.open_connection("rustfs", 9000)
        pending = deque()
        tasks = {
            asyncio.create_task(requests(reader, upstream, pending, number)),
            asyncio.create_task(responses(source, writer, pending, number)),
        }
        done, unfinished = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in unfinished:
            task.cancel()
        await asyncio.gather(*unfinished, return_exceptions=True)
        for task in done:
            task.result()
    except (ConnectionError, EOFError, asyncio.IncompleteReadError) as error:
        log(number, "connection-closed", detail=str(error))
    finally:
        if upstream:
            upstream.close()
        writer.close()


async def main():
    server = await asyncio.start_server(forward, "0.0.0.0", 9000)
    async with server:
        await server.serve_forever()


asyncio.run(main())
