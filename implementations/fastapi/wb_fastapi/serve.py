from os import environ

import uvicorn

from .observability import LOGGING


def main():
    uvicorn.run(
        "wb_fastapi.main:app",
        host=environ["WB_LISTEN_HOST"],
        port=int(environ["WB_LISTEN_PORT"]),
        workers=int(environ["UVICORN_WORKERS"]),
        loop="asyncio",
        http="h11",
        ws="none",
        proxy_headers=False,
        server_header=False,
        access_log=False,
        log_config=LOGGING,
        timeout_keep_alive=5,
        timeout_graceful_shutdown=25,
    )


if __name__ == "__main__":
    main()
