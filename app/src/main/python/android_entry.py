"""Запускает сервер Culinary AI внутри Android-приложения (только на 127.0.0.1)."""
import os
import socket
import sys
import threading

_port = None


def start(app_dir):
    global _port
    if _port:
        return _port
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
