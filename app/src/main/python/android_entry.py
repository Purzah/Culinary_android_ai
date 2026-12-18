"""Запускает сервер Culinary AI внутри Android-приложения (только на 127.0.0.1)."""
import gzip
import os
import shutil
import socket
import sys
import threading

_port = None


def _unpack_catalog(app_dir):
    """База рецептов лежит рядом с main.py как catalog.json.gz (при сборке Android может
    переименовать её в catalog.json, поэтому проверяем содержимое файла, а не его имя)."""
    out_dir = os.path.join(app_dir, "user_data")
    out = os.path.join(out_dir, "catalog.json")
    for name in ("catalog.json.gz", "catalog.json"):
        src = os.path.join(app_dir, name)
        if not os.path.exists(src):
            continue
        os.makedirs(out_dir, exist_ok=True)
        tmp = out + ".tmp"
        with open(src, "rb") as f:
            packed = f.read(2) == b"\x1f\x8b"  # признак gzip-файла
        if packed:
            with gzip.open(src, "rb") as a, open(tmp, "wb") as b:
                shutil.copyfileobj(a, b)
        else:
            shutil.copyfile(src, tmp)
        os.replace(tmp, out)
        os.remove(src)
        return


def start(app_dir):
    global _port
    if _port:
        return _port
    _unpack_catalog(app_dir)
    if not os.path.exists(os.path.join(app_dir, "user_data", "catalog.json")) and \
            not os.path.exists(os.path.join(app_dir, "recipes-2.txt")):
        raise RuntimeError("Нет файла базы рецептов.\n"
                           "Файлы в папке приложения: " + ", ".join(sorted(os.listdir(app_dir))))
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
