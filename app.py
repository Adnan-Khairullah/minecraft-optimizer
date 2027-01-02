"""Local dashboard for optimizer.py. Only this PC can reach it."""
import json
import os
import secrets
import subprocess
import sys
import threading
import time
import traceback
import urllib.request
import webbrowser
import winreg
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import lab
import optimizer as opt

PORT = 8765
TOKEN = secrets.token_urlsafe(24)
scans = {}  # instance path -> last scan, so the page can only send ids, never file edits
work = threading.Lock()  # one scan, apply or undo at a time
status = {"text": ""}
job = None  # the running or last auto-tune or search


def view(r):
    """The part of a scan the page needs."""
    i, pc = r["instance"], r["pc"]
    return dict(
        name=i["name"], path=str(i["root"]), mc=i["mc"], loader=i["loader"], loaderVersion=i["loaderVersion"],
        pc=dict(model=pc["model"], cpu=pc["cpu"], cores=pc["cores"], threads=pc["threads"], ramGb=pc["ramGb"], freeGb=pc["freeGb"],
                gpus=[dict(name=g["name"], vramGb=g["vramGb"], integrated=g["integrated"]) for g in pc["gpus"]]),
        findings=[{k: f[k] for k in ("id", "group", "impact", "title", "why", "now", "to", "kind", "on")} for f in r["findings"]],
        good=r["good"], netError=r["netError"], undo=r["undo"],
        mods=[dict(name=m["name"], version=m["version"], file=m["file"], on=m["on"], update=r["updates"].get(m["file"])) for m in r["mods"]])


def instances(_):
    return [dict(name=i["name"], path=str(i["root"]), mc=i["mc"], loader=i["loader"], mods=i["mods"]) for i in opt.find_instances()]


def scan(body):
    result = opt.scan(body["path"])
    scans[str(result["instance"]["root"])] = result
    return view(result)


def known(body):
    try:
        return scans[body["path"]]
    except KeyError:
        raise opt.UserError("Scan this instance first.")


def apply(body):
    return opt.apply(known(body), set(body["ids"]), lambda t: status.update(text=t))


def start(kind, task):
    def route(body):
        global job
        inst = opt.open_instance(body["path"])
        job = lab.Job(kind, str(inst["root"]), lambda j: task(inst, body, j))
        return job.view()
    return route


def stop(_):
    if job:
        job.stop.set()
        job.text = "Stopping"


def lab_apply(body):
    """Apply what a finished job found. Its own scan is used, so again the page sends only ids."""
    if not job or not job.scan:
        raise opt.UserError("Run the test first.")
    done = opt.apply(job.scan, set(body["ids"]), lambda t: status.update(text=t))
    job.scan = None
    return done


ROUTES = {"/api/instances": instances, "/api/scan": scan, "/api/apply": apply,
          "/api/undo": lambda b: opt.undo(known(b)["instance"]),
          "/api/running": lambda b: opt.running(known(b)["instance"]),
          "/api/status": lambda b: status["text"],
          "/api/job": lambda b: job and job.view(), "/api/stop": stop, "/api/lab-apply": lab_apply,
          "/api/tune": start("tune", lambda i, b, j: lab.tune(i, j)),
          "/api/find-bad": start("bad", lambda i, b, j: lab.find_bad(i, j, bool(b.get("world"))))}
FREE = ("/api/running", "/api/status", "/api/instances", "/api/job", "/api/stop")


class Handler(BaseHTTPRequestHandler):
    seen = time.time()

    def reply(self, code, data, kind="application/json"):
        body = data if isinstance(data, bytes) else json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", kind + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        self.wfile.write(body)

    def local(self):
        # another website can't get past this: wrong Host (DNS rebinding) or no token (CSRF)
        port = self.server.server_address[1]
        return self.headers.get("Host") in (f"127.0.0.1:{port}", f"localhost:{port}")

    def do_GET(self):
        if not self.local():
            return self.reply(403, {"error": "Forbidden"})
        if self.path.split("?")[0] != "/":
            return self.reply(404, {"error": "Not found"})
        page = (opt.HERE / "index.html").read_text(encoding="utf-8").replace("__TOKEN__", TOKEN)
        self.reply(200, page.encode(), "text/html")

    def do_POST(self):
        Handler.seen = time.time()
        if not self.local() or not secrets.compare_digest(self.headers.get("X-Token", ""), TOKEN):
            return self.reply(403, {"error": "This page is out of date. Reload it."})
        route = ROUTES.get(self.path)
        if not route:
            return self.reply(404, {"error": "Not found"})
        held = False
        try:
            size = int(self.headers.get("Content-Length", 0))
            if size > 100_000:
                return self.reply(413, {"error": "Too large"})
            body = json.loads(self.rfile.read(size) or b"{}")
            if self.path not in FREE:
                held = work.acquire(timeout=120)
                if not held:
                    raise opt.UserError("Still busy with the last request. Try again in a moment.")
                if job and job.thread.is_alive():
                    raise opt.UserError("A test is still running. Stop it first, or wait for it.")
                status["text"] = ""
            self.reply(200, {"ok": route(body)})
        except opt.UserError as e:
            self.reply(400, {"error": str(e)})
        except PermissionError as e:
            self.reply(400, {"error": f"Windows blocked access to {e.filename}. Close Minecraft and try again."})
        except (KeyError, TypeError, ValueError, AttributeError, OSError) as e:
            traceback.print_exc()
            self.reply(500, {"error": f"Something went wrong ({type(e).__name__}). Details are in log.txt in the folder {opt.BACKUPS.name}."})
        finally:
            if held:
                work.release()

    def log_message(self, *_):
        pass


class Server(ThreadingHTTPServer):
    allow_reuse_address = False  # on Windows "reuse" would let two copies share one port


def serve(port=PORT):
    try:
        return Server(("127.0.0.1", port), Handler)
    except OSError:  # port taken by another program, let Windows pick a free one
        return Server(("127.0.0.1", 0), Handler)


def already_open():
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/", timeout=2) as r:
            return b"<title>Minecraft Optimizer</title>" in r.read(2000)
    except OSError:
        return False


def browser():
    """Edge or Chrome, which can show a page as a plain window. None if Firefox is the default: it can only open a tab."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\Shell\Associations\UrlAssociations\http\UserChoice") as key:
            if winreg.QueryValueEx(key, "ProgId")[0].startswith("Firefox"):
                return None
    except OSError:  # no default chosen
        pass
    for exe in ("msedge.exe", "chrome.exe"):
        for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            try:
                path = winreg.QueryValue(root, "SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\App Paths\\" + exe)
            except OSError:
                continue
            if os.path.isfile(path):
                return path


def show(url):
    """Open the window and wait until it is closed."""
    exe = browser()
    if exe:
        # its own profile keeps the window apart from the user's browser, so its process ends with the window
        profile = opt.BACKUPS / "window"
        # Windows may set this for programs it doesn't know. Edge then restarts itself, which looks like a closed window
        env = {k: v for k, v in os.environ.items() if k != "__COMPAT_LAYER"}
        subprocess.run([exe, f"--app={url}", f"--user-data-dir={profile}", "--window-size=1280,900", "--no-first-run",
                        "--no-default-browser-check", "--disable-background-mode", "--disable-sync", "--disable-extensions"], env=env)
        return
    webbrowser.open(url)
    left = 180  # an open tab calls every minute: stop 15 minutes after the last call, not counting time the PC was asleep
    while left:
        seen = Handler.seen
        time.sleep(5)
        left = left - 1 if Handler.seen == seen else 180


def main():
    opt.BACKUPS.mkdir(exist_ok=True)
    if sys.stderr is None:  # started without a console
        sys.stderr = open(opt.BACKUPS / "log.txt", "a", encoding="utf-8", buffering=1)
    server = serve()
    # look for another copy only when the port is taken: asking a free port takes Windows 2 seconds
    if server.server_address[1] != PORT and already_open():
        server.server_close()
        return show(f"http://127.0.0.1:{PORT}/")
    if "--no-window" in sys.argv:
        return server.serve_forever()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    show(f"http://127.0.0.1:{server.server_address[1]}/")
    if job and job.thread.is_alive():  # stop the test game and delete its copy
        job.stop.set()
        job.thread.join()
    work.acquire(timeout=300)  # closing the window must not cut off changes that are being applied


if __name__ == "__main__":
    main()
