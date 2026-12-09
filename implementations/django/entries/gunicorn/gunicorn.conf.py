import os


bind = f'{os.environ["WB_LISTEN_HOST"]}:{os.environ["WB_LISTEN_PORT"]}'
worker_class = "gthread"
workers = int(os.environ["GUNICORN_WORKERS"])
threads = int(os.environ["GUNICORN_THREADS"])
worker_connections = 128
keepalive = 5
timeout = 30
graceful_timeout = 25
accesslog = None
errorlog = "-"
loglevel = "info"
forwarded_allow_ips = "127.0.0.1"
control_socket_disable = True

logconfig_dict = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"operational": {"()": "benchmark.logging.OperationalFormatter"}},
    "handlers": {"stderr": {"class": "logging.StreamHandler", "formatter": "operational"}},
    "root": {"handlers": ["stderr"], "level": "INFO"},
    "loggers": {
        "gunicorn.error": {"handlers": ["stderr"], "level": "INFO", "propagate": False},
        "gunicorn.access": {"handlers": [], "propagate": False},
    },
}


def post_worker_init(worker):
    from benchmark.storage import object_store

    object_store(10)
    object_store(1, 1)
