"""Запускает сервер Culinary AI внутри Android-приложения (только на 127.0.0.1)."""
import gzip
import os
import shutil
import socket
import sys
import threading

_port = None


def _unpack_catalog(app_dir):
    """База рецептов поставляется сжатой (catalog.json.gz): при первом запуске распаковываем её."""
    gz = os.path.join(app_dir, "catalog.json.gz")
    if not os.path.exists(gz):
        return
    out_dir = os.path.join(app_dir, "user_data")
    os.makedirs(out_dir, exist_ok=True)
    out = os.path.join(out_dir, "catalog.json")
    tmp = out + ".tmp"
    with gzip.open(gz, "rb") as src, open(tmp, "wb") as dst:
        shutil.copyfileobj(src, dst)
    os.replace(tmp, out)
    os.remove(gz)


def start(app_dir):
    global _port
    if _port:
        return _port
    _unpack_catalog(app_dir)
    os.chdir(app_dir)
    sys.path.insert(0, app_dir)
    import main  # исходный main.py проекта, без изменений
    from werkzeug.serving import make_server

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = make_server("127.0.0.1", port, main.app, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    _port = port
    return port
