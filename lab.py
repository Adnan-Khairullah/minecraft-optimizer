"""Everything that starts the game or builds an instance: auto-tune, bad mod finder, version mover.

All tests run in a copy of the instance, in Prism's instances folder, and the copy is deleted afterwards.
"""
import ctypes
import json
import os
import re
import shutil
import struct
import subprocess
import threading
import time
import traceback
import zipfile
from ctypes import wintypes as wt
from pathlib import Path

import optimizer as opt

MARK = "made-by-minecraft-optimizer.txt"  # only a folder holding this file is ever deleted
SKIP = {"saves", "logs", "crash-reports", "screenshots", "downloads", "backups", ".bobby", "essential", "replay_recordings", ".mixin.out"}
SETTLE, STILL, FLY = 20, 15, 30  # seconds in the world


class Stopped(Exception):
    """The user pressed Stop or closed the window."""


class Job:
    """One long task in the background. The page asks for `view()` every second."""

    def __init__(self, kind, path, task):
        self.kind, self.path, self.stop = kind, path, threading.Event()
        self.text, self.step, self.steps, self.left = "Getting ready", 0, 0, None
        self.log, self.result, self.error, self.scan = [], None, None, None
        self.thread = threading.Thread(target=self.run, args=(task,), daemon=True)
        self.thread.start()

    def run(self, task):
        awake = ctypes.windll.kernel32.SetThreadExecutionState
        awake(0x80000003)  # keep the PC and its screen on until this thread ends
        try:
            self.result = task(self)
        except Stopped:
            self.error = "Stopped. Nothing in your game was changed."
        except opt.UserError as e:
            self.error = str(e)
        except Exception as e:
            traceback.print_exc()
            self.error = f"Something went wrong ({type(e).__name__}). Details are in log.txt in the folder {opt.BACKUPS.name}."
        finally:
            awake(0x80000000)

    def say(self, text, step=None):
        self.text = text
        if step is not None:
            self.step = step
        self.check()

    def check(self):
        if self.stop.is_set():
            raise Stopped

    def view(self):
        return dict(kind=self.kind, path=self.path, text=self.text, step=self.step, steps=self.steps, left=self.left, log=self.log,
                    result=self.result, error=self.error, running=self.thread.is_alive())


# ---------------------------------------------------------------- the test copy

def prism():
    for base in ("LOCALAPPDATA", "ProgramFiles"):
        for sub in ("Programs/PrismLauncher", "PrismLauncher"):
            exe = Path(os.environ.get(base, "")) / sub / "prismlauncher.exe"
            if exe.is_file():
                return exe
    raise opt.UserError("Prism Launcher wasn't found on this PC. This part needs it to start the game.")


def newest_world(game):
    worlds = [d for d in (game / "saves").glob("*") if (d / "level.dat").is_file()]
    return max(worlds, key=lambda d: (d / "level.dat").stat().st_mtime, default=None)


def delete_copy(root):
    if root.name == opt.TEST_COPY and (root / MARK).is_file():
        shutil.rmtree(root, ignore_errors=True)
        if root.exists():  # a file was still open
            time.sleep(2)
            shutil.rmtree(root, ignore_errors=True)
        if root.exists():  # keep it recognisable, so the next run can delete it
            (root / MARK).write_text("Left over from a test. Minecraft Optimizer deletes this folder next time.")


def job_copy(job):
    """For copytree: big worlds take a while, and Stop should not have to wait for them."""
    def copy(a, b):
        job.check()
        return shutil.copy2(a, b)
    return copy


def set_option(game, key, value):
    """Changes a line of options.txt that is already there, keeping its own way of quoting."""
    file = game / "options.txt"
    text = opt.ini_file(file)
    now = opt.get_value(text, key, ":")
    if now is not None:
        opt.write_text(file, opt.set_value(text, key, ":", f'"{value}"' if now.startswith('"') else value))


class Copy:
    """A throwaway copy of an instance that can be started, watched and stopped."""

    def __init__(self, inst, job):
        if inst["kind"] != "prism":
            raise opt.UserError("This part only works with instances from Prism Launcher.")
        busy = opt.running(inst)
        if busy:
            raise opt.UserError("Close " + " and ".join(busy) + " first.")
        self.exe, self.job, self.source = prism(), job, inst
        self.root = inst["root"].parent / opt.TEST_COPY
        delete_copy(self.root)
        if self.root.exists():
            raise opt.UserError(f"The folder {self.root} is in the way. Rename or delete it.")
        try:
            job.say("Copying your instance")
            self.root.mkdir()
            (self.root / MARK).write_text("A test copy. Minecraft Optimizer deletes this folder when it is done.")
            shutil.copytree(inst["root"], self.root, dirs_exist_ok=True,
                            copy_function=job_copy(job),
                            ignore=lambda d, names: (SKIP - {"logs"}) & set(names) if Path(d) == inst["game"] else ())  # the rules read the logs
            self.game = self.root / inst["game"].name
            (self.game / "saves").mkdir(exist_ok=True)
            self.cfg = self.root / "instance.cfg"
            self.launcher = self.pid = self.java = None
            shutil.copy2(opt.HERE / "framelog.jar", self.game)
            self.config(name="Minecraft Optimizer test", OverrideConsole="true", ShowConsole="false", ShowConsoleOnError="false", AutoCloseConsole="true",
                        OverrideMiscellaneous="true", CloseAfterLaunch="false", QuitAfterGameStop="false", JoinServerOnLaunch="false")
            for key, value in dict(tutorialStep="none", pauseOnLostFocus="false", inactivityFpsLimit="minimized", skipMultiplayerWarning="true", onboardAccessibility="false").items():
                set_option(self.game, key, value)

            # lines of the F3 menu to keep on screen, so you can watch along (1.21.9 and newer; older versions ignore the file)
            shown = ("game_version", "fps", "tps", "gpu_utilization", "memory", "simple_performance_impactors")
            opt.write_text(self.game / "debug-profile.json", json.dumps(dict(custom={"minecraft:" + k: "alwaysOn" for k in shown})))
        except BaseException:
            delete_copy(self.root)
            raise

    def config(self, **values):
        text = opt.read_text(self.cfg)
        for key, value in values.items():
            text = opt.set_value(text, key, "=", value, "General")
        opt.write_text(self.cfg, text)

    def add_world(self, world):
        """A fresh copy of the world with a small data pack that stands still, then flies over new land."""
        target = self.game / "saves" / "test"
        shutil.rmtree(target, ignore_errors=True)
        shutil.copytree(world, target, ignore=shutil.ignore_patterns("session.lock"))
        a, b, c = SETTLE * 20, (SETTLE + STILL) * 20, (SETTLE + STILL + FLY) * 20
        files = {"load": ["scoreboard objectives add mcopt dummy", "scoreboard players set #t mcopt 0"],
                 "tick": ["execute if entity @a run scoreboard players add #t mcopt 1",
                          "execute if score #t mcopt matches 1 run gamemode spectator @a",
                          "execute if score #t mcopt matches 1 run time set 6000", "execute if score #t mcopt matches 1 run weather clear",
                          "execute if score #t mcopt matches 1 as @a at @s run tp @s ~ ~ ~ 0 10",
                          f"execute if score #t mcopt matches {a} run say mcopt still", f"execute if score #t mcopt matches {b} run say mcopt fly",
                          f"execute if score #t mcopt matches {b} as @a at @s run tp @s ~ ~80 ~ 0 25",
                          f"execute if score #t mcopt matches {b}..{c} as @a at @s run tp @s ~ ~ ~1 0 25",
                          f"execute if score #t mcopt matches {c} run say mcopt end"]}
        pack = target / "datapacks" / "mcopt"
        for name, lines in files.items():
            for folder in ("function", "functions"):  # the name changed in 1.21
                for file, text in ((pack / f"data/mcopt/{folder}/{name}.mcfunction", "\n".join(lines) + "\n"),
                                   (pack / f"data/minecraft/tags/{folder}/{name}.json", json.dumps(dict(values=["mcopt:" + name])))):
                    file.parent.mkdir(parents=True, exist_ok=True)
                    opt.write_text(file, text)
        opt.write_text(pack / "pack.mcmeta", json.dumps(dict(pack=dict(description="", pack_format=48, min_format=4, max_format=9999, supported_formats=dict(min_inclusive=4, max_inclusive=9999)))))

    def process(self):
        here = str(self.root).replace("\\", "/").lower()
        return next((pid for name, cmd, pid in opt.processes(("javaw.exe", "java.exe")) if here in cmd.replace("\\", "/").lower()), None)

    def log(self):
        file = self.game / "logs/latest.log"
        try:
            return file.read_bytes().decode("utf-8", "replace") if file.is_file() else ""
        except OSError:
            return ""

    def play(self, world=False):
        """Start the game and watch it until it has shown its menu, or flown its round in the world.
        Returns dict(ok, why, still, fly); still and fly are (average FPS, FPS of the slowest 1% of frames)."""
        for f in ("frames.bin", "framelog.stop"):
            (self.game / f).unlink(missing_ok=True)
        for d in ("logs", "crash-reports"):
            shutil.rmtree(self.game / d, ignore_errors=True)
        before = opt.read_text(self.cfg)
        globe = opt.ini_file(opt.APPDATA / "PrismLauncher/prismlauncher.cfg")
        own = opt.get_value(before, "OverrideJavaArgs", "=", "General") == "true"
        args = (opt.get_value(before, "JvmArgs", "=", "General") if own else opt.get_value(globe, "JvmArgs", "=")) or ""
        self.config(OverrideJavaArgs="true", JvmArgs='"' + (args.strip('"').replace(" -javaagent:framelog.jar", "") + " -javaagent:framelog.jar").strip() + '"')
        try:
            self.launch(world)
            return self.watch(world)
        finally:
            self.quit()
            time.sleep(1.5)  # Prism notes the playing time in instance.cfg first
            opt.write_text(self.cfg, before)

    def launch(self, world):
        """Prism signs in to Minecraft whenever it starts, and Minecraft refuses after about 20 sign-ins in half an hour.
        So it stays open between tests, and only restarts when a Java setting changed: it reads those at its start."""
        text = opt.read_text(self.cfg)
        java = [opt.get_value(text, k, "=", "General") for k in ("JvmArgs", "MaxMemAlloc", "MinMemAlloc", "OverrideMemory")]
        if self.launcher and (java != self.java or self.launcher.poll() is not None):
            self.close_launcher()
        if not self.launcher:
            self.java = java
            self.launcher = subprocess.Popen([str(self.exe)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            time.sleep(5)
        for _ in range(4):
            # hands the request to the Prism that is open, then ends with code 0
            p = subprocess.Popen([str(self.exe), "--launch", self.root.name, *(["--world", "test"] if world else [])], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                if p.wait(10) == 0:
                    return
            except subprocess.TimeoutExpired:  # found no open Prism and became it
                self.launcher = p
                return
            self.job.check()
            time.sleep(3)  # Prism was still starting up
        raise opt.UserError("Prism didn't answer. Close it if it is open, then try again.")

    def close_launcher(self):
        if self.launcher and self.launcher.poll() is None:
            subprocess.run(["taskkill", "/PID", str(self.launcher.pid)], capture_output=True, creationflags=opt.NO_WINDOW)  # like clicking its X
            try:
                self.launcher.wait(8)
            except subprocess.TimeoutExpired:
                self.launcher.kill()
                self.launcher.wait(10)
        self.launcher = None

    def watch(self, world):
        start, marks, ready, shown = time.time(), {}, None, False
        limit = 420 if world else 240
        self.pid = None
        while True:
            self.job.check()
            time.sleep(0.1 if "still" in marks else 0.4)
            now, text = time.time(), self.log()
            if not self.pid:
                self.pid = self.process()
                if not self.pid and now - start > 120:
                    if "HTTP Status 429" in opt.ini_file(opt.APPDATA / "PrismLauncher/logs/PrismLauncher-0.log"):
                        raise opt.UserError("Minecraft's sign-in server wants a break after many starts. Wait about 15 minutes, then try again.")
                    raise opt.UserError("Prism didn't start the game. Open Prism once, check that you are signed in, close it, and try again.")
                if not self.pid:
                    continue
            if not shown and self.frames():
                shown = to_front(self.pid)
            for name in re.findall(r"mcopt (still|fly|end)\b", text):
                marks.setdefault(name, now)
            if "end" in marks:
                return dict(ok=True, why="", still=self.fps(marks["still"] + 1, marks["fly"] - 1), fly=self.fps(marks["fly"] + 2, marks["end"] - 1))
            if not world and re.search(r"Sound engine started|Starting up SoundSystem", text):
                ready = ready or now
                if now - ready > 8:
                    return dict(ok=True, why="", still=None, fly=None)
            crash = next((self.game / "crash-reports").glob("*.txt"), None)
            if crash or now - start > 5 and not self.alive():
                time.sleep(1)
                return dict(ok=False, why=(opt.read_text(crash) if crash else self.log()), report=bool(crash), still=None, fly=None)
            if now - start > limit:
                return dict(ok=False, why=self.log(), still=None, fly=None)

    def alive(self):
        return self.process() is not None

    def frames(self):
        file = self.game / "frames.bin"
        return file.is_file() and file.stat().st_size > 8 + 4 * 30

    def fps(self, start, end):
        data = (self.game / "frames.bin").read_bytes()
        n = (len(data) - 8) // 4
        clock, picked = struct.unpack(">q", data[:8])[0] / 1000, []
        for (us,) in struct.iter_unpack(">i", data[8:8 + n * 4]):
            clock += us / 1e6
            if start <= clock <= end:
                picked.append(us)
        if len(picked) < 20:
            raise opt.UserError("The game showed almost no pictures during the test. Leave its window open and in front.")
        slow = sorted(picked)[-max(1, len(picked) // 100):]
        return round(len(picked) / (sum(picked) / 1e6), 1), round(len(slow) / (sum(slow) / 1e6), 1)

    def quit(self):
        """End the game this copy started."""
        (self.game / "framelog.stop").touch()
        for _ in range(40):
            if not self.alive():
                break
            time.sleep(0.25)
        else:
            subprocess.run(["taskkill", "/F", "/PID", str(self.process())], capture_output=True, creationflags=opt.NO_WINDOW)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close_launcher()
        delete_copy(self.root)


def to_front(pid):
    """Windows slows a covered game down, so bring its window to the front. True once there was a window."""
    u, found = ctypes.windll.user32, []
    u.GetForegroundWindow.restype = wt.HWND

    @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def each(hwnd, _):
        owner = wt.DWORD()
        u.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid and u.IsWindowVisible(hwnd):
            found.append(hwnd)
        return True
    u.EnumWindows(each, 0)
    for hwnd in found:
        if u.GetForegroundWindow() != hwnd:
            u.ShowWindow(wt.HWND(hwnd), 6)  # minimising and restoring is the one way Windows allows this
            u.ShowWindow(wt.HWND(hwnd), 9)
    return bool(found)


# ---------------------------------------------------------------- auto-tune

CAPS = ("video.enableVsync", "video.maxFps")  # first, or everything after them would measure the cap
LOOKS = ("video.renderDistance", "video.simulationDistance", "video.graphicsMode", "video.improvedTransparency", "video.renderClouds", "video.particles", "video.entityShadows",
         "video.entityDistanceScaling", "video.biomeBlendRadius", "iris.", "dh.radius", "dh.quality", "streams.")


def extra_ideas(r):
    """Things worth measuring that no rule can decide: the best answer differs from PC to PC."""
    inst, pc, ids, out = r["instance"], r["pc"], opt.installed_ids(r["mods"]), []
    known = {f["id"] for f in r["findings"]}
    options, cfg, conf = inst["game"] / "options.txt", inst["root"] / "instance.cfg", inst["game"] / "config"

    text = opt.ini_file(options)
    far = opt.number(opt.get_value(text, "renderDistance", ":")) or 0
    if "video.renderDistance" not in known and far >= 8:
        less = int(far) - (4 if far >= 12 else 2)
        out.append(opt.finding("video.renderDistance", "Video", "med", "Shorten render distance", "Each ring of chunks costs more than the last." + (" Distant Horizons draws the rest." if "distanthorizons" in ids else ""),
                               int(far), less, [opt.edit(options, "renderDistance", ":", str(less))], on=False))

    args = (opt.get_value(opt.ini_file(cfg), "JvmArgs", "=", "General") or "").strip('"')
    if "java.gc" not in known and "-XX:+UseZGC" in args:
        g1 = " ".join([a for a in args.split() if not re.match(r"-XX:(\+UseZGC|\+ZGenerational|SoftMaxHeapSize)", a)] + ["-XX:+UseG1GC", "-XX:MaxGCPauseMillis=50"])
        out.append(opt.finding("java.g1", "Memory and Java", "med", "Try Java's other memory cleaner", "ZGC pauses less, G1 leaves more processor time for the game. Which one wins depends on the PC.", "ZGC", "G1",
                               [opt.edit(cfg, "JvmArgs", "=", f'"{g1}"', "General")]))

    dh, c2me = conf / "DistantHorizons.toml", conf / "c2me.toml"
    if "distanthorizons" in ids and dh.is_file():
        text = opt.read_text(dh)
        sec, threads = "client.advanced.graphics.quality", "common.multiThreading"
        radius, now = opt.number(opt.get_value(text, "lodChunkRenderDistanceRadius", "=", sec)) or 0, opt.number(opt.get_value(text, "numberOfThreads", "=", threads)) or 0
        if "dh.radius" not in known and radius >= 96:
            out.append(opt.finding("dh.radius", "Distant Horizons", "med", "Shorten the far view", "Less far land to build, store and draw.", f"{radius:.0f} chunks", f"{radius // 2:.0f} chunks",
                                   [opt.edit(dh, "lodChunkRenderDistanceRadius", "= ", f"{radius // 2:.0f}", sec)], on=False))
        for n in {max(2, int(now) // 2), int(now) + 2} if now and "dh.threads" not in known else ():
            edits = [opt.edit(dh, "numberOfThreads", "= ", str(n), threads)]
            if "c2me" in ids and opt.get_value(opt.ini_file(c2me), "globalExecutorParallelism", "="):
                edits.append(opt.edit(c2me, "globalExecutorParallelism", "= ", str(n)))
            out.append(opt.finding(f"dh.threads.{n}", "Distant Horizons", "med", "Give far terrain " + ("fewer" if n < now else "more") + " workers", "Fewer leave more processor time for your frames, more finish the land sooner.",
                                   f"{now:.0f} threads", f"{n} threads", edits))
    return out


def ideas(r):
    """[(title, findings)] in the order they are tried: invisible ones first, then those that change the look."""
    found = [f for f in r["findings"] if f["kind"] != "note" and f["id"] != "iris.on"] + extra_ideas(r)
    looks = [f for f in found if f["id"].startswith(LOOKS)]
    rest = [f for f in found if f not in looks and f["id"] not in CAPS and not (f["install"] and not f["on"])]
    mods = [f for f in rest if f["install"]]
    out = [("Remove the FPS limits", caps)] if (caps := [f for f in found if f["id"] in CAPS]) else []
    out += [(f["title"], [f]) for f in rest if not f["install"]]
    if mods:
        out.append((f"Add {len(mods)} performance mods" if len(mods) > 1 else mods[0]["title"], mods))
    return out, [(f["title"], [f]) for f in looks]


def score(m):
    """Standing still and flying count the same, and stutter counts too."""
    return (m["still"][0] * m["fly"][0] * m["still"][1] ** 0.5 * m["fly"][1] ** 0.5) ** (1 / 3)


def tune(inst, job):
    world = newest_world(inst["game"])
    if not world:
        raise opt.UserError("Auto-tune needs a singleplayer world to fly through. Make one in this instance, then come back.")
    with Copy(inst, job) as copy:
        job.say("Looking for things to try")
        r = opt.scan(copy.root)
        dynamic = next((m for m in r["mods"] if m["on"] and m["id"] == "dynamic_fps"), None)
        if dynamic:  # it slows the game down when its window isn't in front, which would spoil the numbers
            os.rename(copy.game / "mods" / dynamic["file"], copy.game / "mods" / (dynamic["file"] + ".disabled"))
        hidden, looks = ideas(r)
        job.steps, times = len(hidden) + len(looks) + 3, []

        def measure(label):
            job.say(label, job.step + 1)
            t = time.time()
            copy.add_world(world)
            m = copy.play(world=True)
            times.append(time.time() - t)
            job.left = round((job.steps - job.step) * sum(times) / len(times) / 60)
            return m

        def attempt(n, title, findings):
            """Change the copy and measure. Returns (measurement or None if it crashed, how to take it back)."""
            folder = copy.root / f"step-{n}"
            done = opt.apply(r, {f["id"] for f in findings}, lambda t: job.say(t), folder)
            if not done["settings"] and not done["mods"]:
                return "nothing", folder
            m = measure(title)
            return m if m["ok"] else None, folder

        def back(folder):
            opt.revert(folder, json.loads(opt.read_text(folder / "record.json")))

        first = measure("Measuring your game as it is")
        if not first["ok"]:
            raise opt.UserError("Your game didn't get into the world, so there is nothing to measure. \"Find bad mod\" can look for the reason.")
        again = measure("Measuring it again, to know how much the numbers wobble")
        again = again if again["ok"] else first
        noise = max(0.04, abs(score(first) / score(again) - 1))
        before = {k: tuple(round((a + b) / 2, 1) for a, b in zip(first[k], again[k])) for k in ("still", "fly")}
        best, kept, tried = before, [], []
        r["findings"] += [f for _, fs in hidden + looks for f in fs if f not in r["findings"]]

        for n, (title, findings) in enumerate(hidden + looks):
            visible = n >= len(hidden)
            m, folder = attempt(n, title, findings)
            if m == "nothing":  # the download failed, so there is nothing to judge
                continue
            gain = score(m) / score(best) - 1 if m else None
            helps = m is not None and gain > noise
            tried.append(dict(title=title, ids=[f["id"] for f in findings], looks=visible, helps=helps, gain=None if gain is None else round(gain * 100),
                              now=findings[0]["now"] if len(findings) == 1 else "", to=findings[0]["to"] if len(findings) == 1 else "", why=findings[0]["why"] if len(findings) == 1 else
                              ", ".join(f["title"].removeprefix("Add ") for f in findings), still=m and m["still"], fly=m and m["fly"]))
            job.log.append(tried[-1])
            if helps and not visible:
                best = m
                kept += tried[-1]["ids"]
            else:
                back(folder)
        after = before
        if kept:
            last = measure("Checking everything together once more")
            after = {k: last[k] for k in ("still", "fly")} if last["ok"] else {k: best[k] for k in ("still", "fly")}
    # the ids fit the real instance too, because both were read by the same rules
    real = opt.scan(inst["root"], r["pc"])
    real["findings"] += [f for f in extra_ideas(real) if f["id"] not in {x["id"] for x in real["findings"]}]
    job.scan = real
    gpu = next((g["name"] for g in r["pc"]["gpus"] if not g["integrated"]), r["pc"]["gpus"][0]["name"] if r["pc"]["gpus"] else "")
    return dict(before=before, after=after, tried=tried, noise=round(noise * 100), runs=len(times), name=inst["name"], mc=inst["mc"], mods=sum(m["on"] for m in real["mods"]),
                cpu=r["pc"]["cpu"], gpu=gpu)


# ---------------------------------------------------------------- bad mod finder

class Family:
    """Which mods need which, so that no test fails just because a library is off."""

    def __init__(self, mods, inst):
        self.mods = {m["file"]: m for m in mods if m["on"]}
        given = {}
        for f, m in self.mods.items():
            for i in [m["id"], *m["provides"]]:
                given.setdefault(i, []).append(f)
        ready = opt.built_in(inst) - {"fabric"} | {"minecraft", "fabricloader"}  # Fabric API is the mod called "fabric"
        self.needs = {f: {g for d in m["depends"] if d not in ready for g in given.get(d, [])[:1] if g != f} for f, m in self.mods.items()}

    def with_needs(self, files):
        out, todo = set(), list(files)
        while todo:
            f = todo.pop()
            if f not in out:
                out.add(f)
                todo += self.needs[f]
        return out

    def users(self, file):
        """`file` and everything that can't run without it."""
        return {f for f in self.mods if file in self.with_needs([f])}

    def order(self):
        """Libraries before the mods that use them."""
        return sorted(self.mods, key=lambda f: (len(self.with_needs([f])), f.lower()))


def smallest(items, fails):
    """The few items that make `fails` true together. Halves the list each time: 75 mods take about 7 tests."""
    found, rest = [], list(items)
    while rest and len(found) < 4:
        if found and fails(found):
            break
        low, high = 1, len(rest)  # rest[:high] is known to fail
        while low < high:
            mid = (low + high) // 2
            if fails(found + rest[:mid]):
                high = mid
            else:
                low = mid + 1
        found.append(rest[high - 1])
        rest = rest[:high - 1]
    return found


def suspects(text, game, family):
    """Mods whose own code appears in the crash, the most likely first."""
    score = {}
    for i in re.findall(r"from mod ([\w-]+)|provided by '([\w-]+)'|Mixin apply for mod ([\w-]+) failed", text):
        for f, m in family.mods.items():
            if m["id"] in i:
                score[f] = score.get(f, 0) + 5
    names = [c for c in dict.fromkeys(re.findall(r"^\s+at (?:[\w.-]+//)?([\w.]+)[\w$]*\.[\w$<>]+\(", text, re.M))
             if not re.match(r"(java|javax|jdk|sun|com\.mojang|net\.minecraft|net\.fabricmc|org\.(lwjgl|spongepowered))\.", c)][:40]
    paths = {c.replace(".", "/") + ".class" for c in names}
    for f in family.mods if paths else ():
        try:
            with zipfile.ZipFile(game / "mods" / f) as z:
                hits = len(paths & set(z.namelist()))
        except (OSError, zipfile.BadZipFile):
            continue
        if hits:
            score[f] = score.get(f, 0) + hits
    return sorted(score, key=score.get, reverse=True)[:2]


def loader_says(text):
    """Fabric explains missing and clashing mods itself, so nothing has to be tested."""
    m = re.search(r"(?:Incompatible mods found|Some of your mods are incompatible)[^\n]*\n(.*?)(?=\n\s+at |\n\[|\Z)", text, re.S)
    return [line.strip(" \t-") for line in m[1].splitlines() if re.match(r"\s+- ", line)][:8] if m else []


def find_bad(inst, job, in_world=False):
    world = newest_world(inst["game"]) if in_world else None
    if in_world and not world:
        raise opt.UserError("There is no singleplayer world in this instance to test with.")
    with Copy(inst, job) as copy:
        mods = opt.read_mods(copy.game)
        family = Family(mods, inst)
        if not family.mods:
            raise opt.UserError("This instance has no mods that are switched on.")
        folder, seen, last = copy.game / "mods", {}, {}
        job.steps = 4 + len(family.mods).bit_length()

        def fails(files):
            on = frozenset(family.with_needs(files))
            if on not in seen:
                for f in family.mods:
                    a, b = folder / f, folder / (f + ".disabled")
                    if f in on and b.exists():
                        os.rename(b, a)
                    elif f not in on and a.exists():
                        os.rename(a, b)
                job.say(f"Starting the game with {len(on)} of {len(family.mods)} mods", job.step + 1)
                job.steps = max(job.steps, job.step + 1)
                if world:
                    copy.add_world(world)
                r = copy.play(world=bool(world))
                seen[on] = not r["ok"]
                last.update(why=r["why"], report=r.get("report"))
                job.log.append(dict(mods=len(on), ok=r["ok"]))
            return seen[on]

        everything = list(family.mods)
        if not fails(everything):
            return dict(found=[], text="The game started fine with all your mods. If it only crashes later, in the world, tick \"It crashes inside the world\".")
        why = last["why"]
        told = loader_says(why)
        if told:
            return dict(found=[], text="No test needed: Fabric says what is wrong.", told=told)
        causes = re.findall(r"^Caused by: (.+)", why, re.M)[-1:] + re.findall(r"^((?:[\w$]+\.)+\w*(?:Exception|Error)\b.*)", why, re.M)
        # without a crash report, the errors in the log need not have anything to do with it
        reason = causes[0].strip()[:200] if causes and last["report"] else ""

        bad = []
        for f in [f for f in suspects(why, copy.game, family) if family.users(f) == {f}]:  # a library may only have been misused
            if not fails([x for x in everything if x not in family.users(f)]):
                bad = [f]
                break
        if not bad:
            if fails([]):
                return dict(found=[], text="It crashes even without any mods, so no mod is to blame. Look at the Java settings, the graphics driver or the instance itself.", reason=reason)
            bad = smallest(family.order(), fails)
            if fails([x for x in everything if x not in family.users(bad[-1])]):
                return dict(found=[], names=[family.mods[f]["name"] for f in bad], reason=reason,
                            text="These mods crash the game together, but it still crashes without the last one. There is more than one problem: switch these off, then search again.")
    real = opt.scan(inst["root"])
    extra = []
    for f in bad:
        users = sorted(family.mods[u]["name"] for u in family.users(f) - {f})
        # one of a clashing pair is enough, so only the last one found is ticked
        for u in family.users(f):
            main = u == f
            extra.append(opt.finding(f"bad.{u}", "Mods", "high", f"Switch off {family.mods[u]['name']}", ("This mod makes the game crash." if len(bad) == 1 else "These mods crash the game together. Switching off one is enough.") + (" Also needed off: " + ", ".join(users) + "." if users else "")
                                     if main else f"It can't run without {family.mods[f]['name']}.", "on", "off", disable=u, on=f == bad[-1]))
    real["findings"] = [f for f in real["findings"] if f["id"] not in {x["id"] for x in extra}] + extra
    job.scan = real
    return dict(found=[{k: f[k] for k in ("id", "title", "why", "on")} | dict(update=real["updates"].get(f["disable"])) for f in extra], names=[family.mods[f]["name"] for f in bad], reason=reason,
                text="Found it." if len(bad) == 1 else "Found it: these don't work together.")
