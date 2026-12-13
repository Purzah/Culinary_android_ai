"""Culinary AI — приложение в окне (и на телефоне).

  python main.py            окно приложения на компьютере
  python main.py --phone    то же + доступ с телефона по домашнему Wi-Fi
  python main.py --browser  открыть во вкладке браузера
  python main.py --server   только сервер, без окна
На самом телефоне запускайте start_phone.py (он сам доустановит библиотеки).
"""
import argparse
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path
from urllib.request import Request, urlopen

from flask import Flask, jsonify, request, abort, Response, send_from_directory
from werkzeug.serving import make_server

from src.recommender import RecipeRecommender
from src.page_details import get_details, UA

ROOT = Path(__file__).resolve().parent
TITLE = "Culinary AI"

app = Flask(__name__, static_folder="web/static", static_url_path="/static")
rec = RecipeRecommender()
by_id = {r["recipe_id"]: r for r in rec.recipes}


def _diet_ids():
    """?diets=a,b или JSON-список -> список id."""
    raw = request.args.get("diets", "")
    return [x for x in raw.split(",") if x.strip()]


@app.get("/")
def index():
    return send_from_directory("web", "index.html")


@app.get("/manifest.webmanifest")
def manifest():
    return send_from_directory("web", "manifest.webmanifest", mimetype="application/manifest+json")


@app.get("/api/info")
def info():
    return jsonify(title=TITLE, lan_url=app.config.get("LAN_URL"))


@app.get("/api/diets")
def diets():
    eng = rec.diet_engine
    return jsonify(kinds=eng.kinds, diets=eng.describe())


@app.get("/api/products")
def products():
    try:
        return jsonify(rec.allowed_products(_diet_ids()))
    except ValueError as e:
        return jsonify(error=str(e)), 400


@app.post("/api/recommend")
def recommend():
    body = request.get_json(silent=True) or {}
    try:
        return jsonify(rec.recommend(body.get("products", []), limit=30, diets=body.get("diets", [])))
    except ValueError as e:
        return jsonify(error=str(e)), 400


@app.get("/api/recipe/<int:rid>")
def recipe(rid):
    r = by_id.get(rid) or abort(404)
    d = get_details(r["source_url"])
    return jsonify(title=r["title"], ingredient_lines=r["ingredient_lines"], **d)


@app.get("/img")
def img():
    """Proxy images (sites often block hotlinking without a Referer)."""
    url = request.args.get("u", "")
    if not url.startswith("https://") or "povarenok.ru" not in url.split("/")[2]:
        abort(400)
    req = Request(url, headers={"User-Agent": UA, "Referer": "https://www.povarenok.ru/"})
    try:
        with urlopen(req, timeout=15) as r:
            return Response(r.read(), mimetype=r.headers.get("Content-Type", "image/jpeg"),
                            headers={"Cache-Control": "max-age=604800"})
    except Exception:
        abort(502)


# ---------------------------------------------------------------- запуск окна

class WindowApi:
    """Методы, доступные из страницы внутри окна (pywebview)."""
    def open_external(self, url):
        if str(url).startswith("https://www.povarenok.ru/"):
            webbrowser.open(url)


def lan_ip():
    """IP компьютера в домашней сети (пакеты при этом не отправляются)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            return s.getsockname()[0]
    except OSError:
        try:
            return socket.gethostbyname(socket.gethostname())
        except OSError:
            return None


def free_port(preferred, host):
    for port in [preferred] + list(range(preferred + 1, preferred + 20)):
        with socket.socket() as s:
            try:
                s.bind((host, port))
                return port
            except OSError:
                continue
    raise RuntimeError("Не нашёл свободный порт")


def find_app_browser():
    """Chrome/Edge для режима «окно приложения» (без вкладок и адресной строки)."""
    candidates = []
    if sys.platform.startswith("win"):
        for base in filter(None, (os.environ.get("PROGRAMFILES"), os.environ.get("PROGRAMFILES(X86)"),
                                  os.environ.get("LOCALAPPDATA"))):
            candidates += [Path(base) / "Microsoft/Edge/Application/msedge.exe",
                           Path(base) / "Google/Chrome/Application/chrome.exe"]
    elif sys.platform == "darwin":
        candidates += [Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
                       Path("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge")]
    for exe in candidates:
        if exe.exists():
            return str(exe)
    for name in ("microsoft-edge", "google-chrome", "chromium", "chromium-browser", "chrome"):
        if shutil.which(name):
            return shutil.which(name)
    return None


def open_in_browser(url):
    """Открывает адрес в браузере (на Android в Termux — через termux-open-url)."""
    if shutil.which("termux-open-url"):
        subprocess.Popen(["termux-open-url", url])
    else:
        webbrowser.open(url)


def open_window(url):
    """Открывает окно приложения. Возвращает True, если окно было и закрыто."""
    try:
        import webview  # pywebview: родное окно ОС
    except ImportError:
        webview = None
    if webview:
        try:
            webview.create_window(TITLE, url, width=1100, height=780, min_size=(380, 560), js_api=WindowApi())
            # private_mode=False + storage_path: выбранные диеты запоминаются между запусками
            webview.start(private_mode=False, storage_path=str(ROOT / "user_data" / "webview"))
            return True
        except Exception as e:
            print(f"Родное окно не открылось ({e}), пробую Chrome/Edge…")
    exe = find_app_browser()
    if exe:
        profile = ROOT / "user_data" / "window_profile"  # отдельный профиль: процесс живёт, пока открыто окно
        profile.mkdir(parents=True, exist_ok=True)
        started = time.time()
        proc = subprocess.Popen([exe, f"--app={url}", "--window-size=1100,780",
                                 f"--user-data-dir={profile}", "--no-first-run",
                                 "--no-default-browser-check"])
        proc.wait()
        return time.time() - started > 3  # быстрый выход = окно передали уже запущенному браузеру
    return False


def main(argv=None):
    ap = argparse.ArgumentParser(description=TITLE)
    ap.add_argument("--phone", action="store_true", help="разрешить доступ с телефона по Wi-Fi")
    ap.add_argument("--browser", action="store_true", help="открыть во вкладке браузера")
    ap.add_argument("--server", action="store_true", help="только сервер, без окна")
    ap.add_argument("--port", type=int, default=5000)
    args = ap.parse_args(argv)

    host = "0.0.0.0" if (args.phone or args.server) else "127.0.0.1"
    port = free_port(args.port, host)
    local_url = f"http://127.0.0.1:{port}"
    if host == "0.0.0.0":
        ip = lan_ip()
        if ip:
            app.config["LAN_URL"] = f"http://{ip}:{port}"

    server = make_server(host, port, app, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(f"{TITLE}: {local_url}")
    if app.config.get("LAN_URL"):
        print(f"С телефона (в той же Wi-Fi сети): {app.config['LAN_URL']}")
        print("Если не открывается — разрешите Python в брандмауэре Windows для частных сетей.")

    try:
        if args.server:
            print("Сервер работает. Остановить: Ctrl+C")
        elif args.browser:
            open_in_browser(local_url)
            print(f"Если страница не открылась сама, откройте в браузере адрес {local_url}")
            print("Остановить: Ctrl+C")
        elif open_window(local_url):
            return  # окно закрыто — выходим вместе с сервером
        else:
            print("Не нашёл способ открыть окно — открываю в браузере. Остановить: Ctrl+C")
            open_in_browser(local_url)
        threading.Event().wait()
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()


if __name__ == "__main__":
    main()
