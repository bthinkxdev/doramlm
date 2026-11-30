import multiprocessing
import os

bind = os.environ.get("GUNICORN_BIND", "unix:/run/dora/gunicorn.sock")
umask = 0o007  # the socket is readable and writable by the web server's group only
# Each worker keeps its own database pool (DB_POOL_MAX_SIZE), so workers x pool size must stay
# below PostgreSQL's max_connections.
workers = int(os.environ.get("GUNICORN_WORKERS", min(max(3, multiprocessing.cpu_count() + 1), 9)))
worker_class = "sync"
timeout = int(os.environ.get("GUNICORN_TIMEOUT", 60))
graceful_timeout = 30
keepalive = 5
max_requests = 1000
max_requests_jitter = 50
accesslog = os.environ.get("GUNICORN_ACCESS_LOG", "-")
errorlog = os.environ.get("GUNICORN_ERROR_LOG", "-")
loglevel = os.environ.get("GUNICORN_LOG_LEVEL", "info")
capture_output = True
