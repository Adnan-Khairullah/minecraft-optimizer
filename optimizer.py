"""Scan a Minecraft instance and this PC, work out what to change, apply it, undo it.

Python standard library only. The dashboard (app.py) is a thin layer over this file.
"""
import collections
import concurrent.futures
import ctypes
import functools
import gzip
import hashlib
import io
import json
import os
import re
import shutil
import ssl
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from ctypes import wintypes as wt
from pathlib import Path

HERE = Path(__file__).resolve().parent
BACKUPS = Path.home() / "Minecraft Optimizer backups"  # outside the program, so updating or sharing it is safe
APPDATA = Path(os.environ.get("APPDATA", Path.home()))
API = "https://api.modrinth.com/v2/"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class UserError(Exception):
    """Something the user can act on. The message is shown as it is."""


# ---------------------------------------------------------------- text files

def read_text(path):
    # surrogateescape + newline="" keep every byte we don't touch exactly as it was
    with open(path, encoding="utf-8", errors="surrogateescape", newline="") as f:
        return f.read()


def write_text(path, text):
    tmp = Path(str(path) + ".optimizer-tmp")
    with open(tmp, "w", encoding="utf-8", errors="surrogateescape", newline="") as f:
        f.write(text)
    os.replace(tmp, path)


def _find(text, key, sep, section):
    """(start, end) of the value of `key`, or None. `section` is a [toml/ini] header."""
    start, end = 0, len(text)
    if section:
        head = re.search(r"^[ \t]*\[" + re.escape(section) + r"\][ \t]*\r?$", text, re.M)
        if not head:
            return None
        start = head.end()
        nxt = re.compile(r"^[ \t]*\[[^\]\r\n]+\][ \t]*\r?$", re.M).search(text, start)
        end = nxt.start() if nxt else end
    line = re.compile(r"^[ \t]*" + re.escape(key) + r"[ \t]*" + sep + r"[ \t]*([^\r\n]*)", re.M)
    m = line.search(text, start, end)
    if not m:
        return None
    raw = m.group(1).rstrip()
    if key.startswith('"') and raw.endswith(","):  # a JSON line keeps its comma
        raw = raw[:-1].rstrip()
    return m.start(1), m.start(1) + len(raw)


def get_value(text, key, sep, section=None):
    at = _find(text, key, sep, section)
    return text[at[0]:at[1]] if at else None


def set_value(text, key, sep, value, section=None):
    """Replace a value. A missing key is added (value None removes the line)."""
    at = _find(text, key, sep, section)
    nl = "\r\n" if "\r\n" in text else "\n"
    if at and value is not None:
        return text[:at[0]] + value + text[at[1]:]
    if at:
        a = text.rfind("\n", 0, at[0]) + 1
        b = text.find("\n", at[1])
        return text[:a] + (text[b + 1:] if b >= 0 else "")
    if value is None:
        return text
    if section:
        head = re.search(r"^[ \t]*\[" + re.escape(section) + r"\][ \t]*\r?\n?", text, re.M)
        if not head:
            raise UserError(f"Section [{section}] is missing, so {key} was not set.")
        return text[:head.end()] + f"{key}{sep}{value}{nl}" + text[head.end():]
    return text + ("" if not text or text.endswith("\n") else nl) + f"{key}{sep}{value}{nl}"


# ---------------------------------------------------------------- versions

def _ver(v):
    core = re.split(r"[-+]", str(v).strip(), maxsplit=1)[0]
    return tuple(int(re.match(r"\d*", p).group() or 0) for p in core.split("."))


def _cmp(a, b):
    n = max(len(a), len(b))
    a, b = a + (0,) * (n - len(a)), b + (0,) * (n - len(b))
    return (a > b) - (a < b)


def satisfies(version, predicate):
    """Fabric version predicate. shortcut: ignores pre-release tags, upgrade if a mod needs them."""
    if isinstance(predicate, list):
        return any(satisfies(version, p) for p in predicate)
    v = _ver(version)
    for part in str(predicate).split():
        op, want = re.match(r"(>=|<=|>|<|=|~|\^)?(.*)", part).groups()
        if want in ("*", ""):
            continue
        fixed = re.split(r"\.[xX*]", want)[0]
        w = _ver(fixed)
        c = _cmp(v, w)
        if op == "~":
            ok = c >= 0 and v[:2] == (w + (0, 0))[:2]
        elif op == "^":
            ok = c >= 0 and v[:1] == w[:1]
        elif op in (">=", "<=", ">", "<"):
            ok = {">=": c >= 0, "<=": c <= 0, ">": c > 0, "<": c < 0}[op]
        else:
            ok = v[:len(w)] == w if fixed != want else c == 0
        if not ok:
            return False
    return True


# ---------------------------------------------------------------- this PC

PC_SCRIPT = r"""
$ErrorActionPreference='SilentlyContinue'
[Console]::OutputEncoding=[Text.Encoding]::UTF8
# name the properties: asking for everything makes Windows sample the CPU load for a full second
$cs=Get-CimInstance Win32_ComputerSystem -Property Manufacturer,Model,TotalPhysicalMemory; $os=Get-CimInstance Win32_OperatingSystem -Property FreePhysicalMemory
$cpu=@(Get-CimInstance Win32_Processor -Property Name,NumberOfCores,NumberOfLogicalProcessors)[0]; $vc=@(Get-CimInstance Win32_VideoController)
$reg=Get-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}\0*'
$gpus=@($vc | ForEach-Object { $n=$_.Name; $m=@($reg | Where-Object { $_.DriverDesc -eq $n } | ForEach-Object { $_.'HardwareInformation.qwMemorySize' } | Where-Object { $_ })
  @{ name=$n; vram=[double]($m | Select-Object -First 1); hz=$_.CurrentRefreshRate; width=$_.CurrentHorizontalResolution; height=$_.CurrentVerticalResolution } })
$top=@(Get-Process | Group-Object Name | ForEach-Object { @{ name=$_.Name; mb=[int](($_.Group | Measure-Object WorkingSet64 -Sum).Sum/1MB) } } | Sort-Object { -$_.mb } | Select-Object -First 14)
$pref=Get-ItemProperty 'HKCU:\Software\Microsoft\DirectX\UserGpuPreferences'
$prefs=@{}; if($pref){ $pref.PSObject.Properties | Where-Object { $_.Name -like '*.exe' } | ForEach-Object { $prefs[$_.Name]=[string]$_.Value } }
@{ model="$($cs.Manufacturer) $($cs.Model)"; cpu=$cpu.Name; cores=[int]$cpu.NumberOfCores; threads=[int]$cpu.NumberOfLogicalProcessors
  ram=[double]$cs.TotalPhysicalMemory; free=[double]$os.FreePhysicalMemory*1024; gpus=$gpus; top=$top; gpuPrefs=$prefs
  battery=@(Get-CimInstance Win32_Battery | ForEach-Object { [int]$_.BatteryStatus }); plan=(powercfg.exe /getactivescheme | Out-String).Trim()
  gameMode=(Get-ItemProperty 'HKCU:\Software\Microsoft\GameBar').AutoGameModeEnabled } | ConvertTo-Json -Depth 5 -Compress
"""


def powershell(script, timeout=40):
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                             capture_output=True, timeout=timeout, creationflags=NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise UserError(f"Windows did not answer when asked about this PC ({type(e).__name__}).")
    return out.stdout.decode("utf-8", "replace").strip()


def read_pc():
    try:
        pc = json.loads(powershell(PC_SCRIPT))
    except ValueError:
        raise UserError("Could not read this PC's specs from Windows.")
    pc["ramGb"] = pc["ram"] / 2**30
    pc["freeGb"] = pc["free"] / 2**30
    for g in pc["gpus"]:
        g["vramGb"] = g["vram"] / 2**30
        g["integrated"] = is_integrated(g["name"])
    pc["gpus"].sort(key=lambda g: (g["integrated"], -g["vramGb"]))
    pc["tier"] = gpu_tier(pc["gpus"])
    pc["gpuWatts"] = gpu_watts()
    return pc


def gpu_watts():
    """(allowed now, most the chip supports) for NVIDIA cards, else None. Laptops often run far below the maximum."""
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=enforced.power.limit,power.max_limit", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=10, creationflags=NO_WINDOW).stdout
        now, most = map(float, out.splitlines()[0].split(","))
        return now, most
    except (OSError, ValueError, IndexError, subprocess.TimeoutExpired):
        return None


def is_integrated(name):
    return bool(re.search(r"Intel.*(UHD|HD Graphics|Iris|Arc(\(TM\))? Graphics)|Radeon\(TM\) Graphics|Radeon Graphics|Radeon(\(TM\))? \d{3}M|Vega \d+ Graphics", name, re.I))


def gpu_tier(gpus):
    """0 integrated, 1 up to 5 GB, 2 up to 9 GB, 3 more."""
    best = next((g for g in gpus if not g["integrated"]), None)
    if not best:
        return 0
    return 1 if best["vramGb"] <= 5 else 2 if best["vramGb"] <= 9 else 3


def processes(names):
    """[(name, command line, process id)] of running programs. Asks Windows directly, because this runs every
    few seconds while the page is open and starting PowerShell for it costs 0.6 s of processor time."""
    k32, nt = ctypes.WinDLL("kernel32"), ctypes.WinDLL("ntdll")
    k32.CreateToolhelp32Snapshot.restype = k32.OpenProcess.restype = ctypes.c_void_p

    class Entry(ctypes.Structure):
        _fields_ = [("size", wt.DWORD), ("usage", wt.DWORD), ("pid", wt.DWORD), ("heap", ctypes.c_size_t), ("module", wt.DWORD),
                    ("threads", wt.DWORD), ("parent", wt.DWORD), ("priority", wt.LONG), ("flags", wt.DWORD), ("name", wt.WCHAR * 260)]

    class Text(ctypes.Structure):  # UNICODE_STRING
        _fields_ = [("length", wt.USHORT), ("room", wt.USHORT), ("at", ctypes.c_void_p)]

    snap = ctypes.c_void_p(k32.CreateToolhelp32Snapshot(2, 0))
    if snap.value in (None, ctypes.c_void_p(-1).value):
        raise UserError("Windows did not list the running programs. Try again.")
    entry, found = Entry(size=ctypes.sizeof(Entry)), []
    more = k32.Process32FirstW(snap, ctypes.byref(entry))
    while more:
        if entry.name.lower() in names:
            cmd, handle = "", ctypes.c_void_p(k32.OpenProcess(0x1000, False, entry.pid))  # limited query right
            if handle:
                buf = ctypes.create_string_buffer(70000)
                if nt.NtQueryInformationProcess(handle, 60, buf, len(buf), None) == 0:  # 60 = command line
                    t = Text.from_buffer(buf)
                    cmd = ctypes.wstring_at(t.at, t.length // 2)
                k32.CloseHandle(handle)
            found.append((entry.name.lower(), cmd, entry.pid))
        more = k32.Process32NextW(snap, ctypes.byref(entry))
    k32.CloseHandle(snap)
    return found


def running(instance):
    """What has to be closed before files may change."""
    game = str(instance["root"]).replace("\\", "/").lower().rstrip("/") + "/"  # not "26.3 (2)" when asked about "26.3"
    found = set()
    for name, cmd, _ in processes(("javaw.exe", "java.exe", "prismlauncher.exe")):
        if name == "prismlauncher.exe":
            if instance["kind"] == "prism":
                found.add("Prism Launcher")
        elif not cmd or game in re.sub(r"[\s\";]", "/", cmd.replace("\\", "/").lower() + " ") or game in cmd.replace("\\", "/").lower():  # can't read it: assume it is the game
            found.add("Minecraft")
    return sorted(found)


# ---------------------------------------------------------------- instances

def ini_file(path):
    return read_text(path) if path.is_file() else ""


def prism_instance(root):
    game = next((root / n for n in ("minecraft", ".minecraft") if (root / n).is_dir()), None)
    if not game:
        return None
    cfg = ini_file(root / "instance.cfg")
    mc = loader = loader_version = None
    try:
        for c in json.loads(read_text(root / "mmc-pack.json"))["components"]:
            uid, ver = c.get("uid"), c.get("version") or c.get("cachedVersion")
            if uid == "net.minecraft":
                mc = ver
            for u, name in (("net.fabricmc.fabric-loader", "fabric"), ("org.quiltmc.quilt-loader", "quilt"),
                            ("net.neoforged", "neoforge"), ("net.minecraftforge", "forge")):
                if uid == u:
                    loader, loader_version = name, ver
    except (OSError, ValueError, KeyError):
        pass
    name = get_value(cfg, "name", "=", "General") or root.name
    return dict(kind="prism", name=name.strip('"'), root=root, game=game, mc=mc, loader=loader, loaderVersion=loader_version)


def from_version_name(name):
    """The launcher's own names: fabric-loader-0.18.1-1.21.10, 1.20.1-forge-47.2.0, 1.21.10-OptiFine_HD_U_J7, 1.8.9"""
    m = re.match(r"fabric-loader-([^-]+)-(.+)", name)
    if m:
        return m[2], "fabric", m[1]
    other = re.search(r"neoforge|forge|quilt", name, re.I)
    m = re.match(r"\d+\.\d+(\.\d+)?", name)
    return m and m[0], other and other[0].lower(), None


def plain_instance(game, name):
    """.minecraft, a Modrinth/CurseForge/ATLauncher profile, or any folder with a mods folder."""
    mc = loader = loader_version = None
    try:  # CurseForge
        info = json.loads(read_text(game / "minecraftinstance.json"))
        mc = info.get("gameVersion")
        found = re.match(r"(\w+)-([\d.]+)", (info.get("baseModLoader") or {}).get("name", ""))
        if found:
            loader, loader_version = found[1].lower(), found[2]
    except (OSError, ValueError, AttributeError):
        pass
    for text in recent_logs(game, 1) if not mc else ():
        m = re.search(r"Loading Minecraft (\S+) with (Fabric|Quilt) Loader (\S+)", text)
        if m:
            mc, loader, loader_version = m[1], m[2].lower(), m[3]
        elif re.search(r"Forge Mod Loader version|--fml\.(neoF|f)orgeVersion", text):
            loader = "forge"
    if not mc and not loader:
        try:
            profiles = json.loads(read_text(game / "launcher_profiles.json"))["profiles"].values()
            mc, loader, loader_version = from_version_name(max(profiles, key=lambda p: p.get("lastUsed", ""))["lastVersionId"])
        except (OSError, ValueError, KeyError):
            pass
    return dict(kind="plain", name=name, root=game, game=game, mc=mc, loader=loader, loaderVersion=loader_version)


TEST_COPY = "optimizer-test"  # the instance lab.py makes to try things out
OTHER = {"forge": "Forge", "neoforge": "NeoForge", "quilt": "Quilt"}


def open_instance(path):
    inst = read_instance(path)
    if inst["loader"] not in (None, "fabric"):
        raise UserError(f"This one uses {OTHER.get(inst['loader'], 'another mod loader')}. Minecraft Optimizer only works with Fabric.")
    return inst


def read_instance(path):
    p = Path(str(path).strip().strip('"'))
    if not p.is_absolute() or not p.is_dir():
        raise UserError("That folder does not exist. Paste the full path of the instance folder.")
    if p.name.lower() == "mods":
        p = p.parent
    if p.name in ("minecraft", ".minecraft") and (p.parent / "instance.cfg").is_file():
        p = p.parent
    if (p / "instance.cfg").is_file():
        inst = prism_instance(p)
        if inst:
            return inst
    if (p / "mods").is_dir() or (p / "options.txt").is_file():
        return plain_instance(p, p.name)
    raise UserError("No Minecraft files there. Pick the folder that contains 'mods' or 'options.txt'.")


def find_instances():
    found = []
    prism = APPDATA / "PrismLauncher"
    base = get_value(ini_file(prism / "prismlauncher.cfg"), "InstanceDir", "=") or "instances"
    parents = [prism / base.strip('"'), APPDATA / "ModrinthApp/profiles",
               Path.home() / "curseforge/minecraft/Instances", APPDATA / "ATLauncher/instances"]
    folders = [d for p in parents if p.is_dir() for d in sorted(p.iterdir()) if d.is_dir()]
    for d in folders + [APPDATA / ".minecraft"]:
        if d.name == TEST_COPY:
            continue
        try:
            inst = open_instance(d)
        except UserError:
            continue
        mods = inst["game"] / "mods"
        inst["mods"] = len(list(mods.glob("*.jar"))) if mods.is_dir() else 0
        opts = inst["game"] / "options.txt"
        inst["used"] = opts.stat().st_mtime if opts.is_file() else 0
        found.append(inst)
    return sorted(found, key=lambda i: (i["mods"] > 0, i["used"]), reverse=True)


# ---------------------------------------------------------------- mods

def _fabric(z):
    m = json.loads(z.read("fabric.mod.json").decode("utf-8", "replace"), strict=False)
    return dict(id=m["id"], name=m.get("name") or m["id"], version=str(m.get("version", "")), depends=m.get("depends") or {},
                breaks=m.get("breaks") or {}, also=m.get("provides") or [], jars=[j["file"] for j in m.get("jars") or []])


def _describe(z):
    names = set(z.namelist())
    if "optifine/Installer.class" in names:
        return dict(id="optifine", name="OptiFine", version="", depends={}, breaks={}, also=[], jars=[])
    return _fabric(z) if "fabric.mod.json" in names else None


def _nested(z, files, ids, depth=0):
    for file in files:
        try:
            # unpack the inner jar once: reading it in place unpacks it again at every backwards seek
            with zipfile.ZipFile(io.BytesIO(z.read(file))) as inner:
                m = _describe(inner)
                if m and m["id"]:
                    ids.update({i: m["version"] or "0" for i in [m["id"], *m["also"]]})
                    if depth < 4:
                        _nested(inner, m["jars"], ids, depth + 1)
        except (KeyError, ValueError, TypeError, IndexError, zipfile.BadZipFile, OSError):
            continue


def read_mod(path):
    data = path.read_bytes()
    mod = dict(file=path.name, size=len(data), sha1=hashlib.sha1(data).hexdigest(), on=path.suffix == ".jar",
               id=None, name=path.name, version="", depends={}, breaks={}, provides={})
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            m = _describe(z)
            if m:
                mod.update({k: m[k] for k in ("id", "name", "version", "depends", "breaks")})
                mod["provides"].update({i: mod["version"] for i in m["also"]})
                _nested(z, m["jars"], mod["provides"])
    except (zipfile.BadZipFile, OSError):
        mod["broken"] = True
    except (KeyError, ValueError, TypeError, IndexError, AttributeError):
        pass  # the jar is fine, only its description is odd
    return mod


@functools.lru_cache(maxsize=2000)
def _unchanged_mod(path, size, changed):
    """A jar with the same size and date is only read once while the page is open."""
    return read_mod(path)


def read_mods(game):
    folder = game / "mods"
    if not folder.is_dir():
        return []
    files = [f for f in sorted(folder.iterdir()) if f.name.endswith((".jar", ".jar.disabled")) and f.is_file()]
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        return list(pool.map(lambda f: _unchanged_mod(f, f.stat().st_size, f.stat().st_mtime_ns), files))


def installed_ids(mods):
    ids = {}
    for m in mods:
        if m["on"]:
            ids.update(m["provides"])
    for m in mods:
        if m["on"] and m["id"]:
            ids[m["id"]] = m["version"]
    return ids


# ---------------------------------------------------------------- Modrinth

def fetch(req, timeout):
    """Windows only installs some web certificates the first time one of its own programs needs them, and
    Python can't trigger that. So on a fresh PC let PowerShell visit the site once, then try again."""
    try:
        return urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.URLError as e:
        if not isinstance(e.reason, ssl.SSLCertVerificationError):
            raise
    powershell(f"try {{ $null = Invoke-WebRequest -UseBasicParsing 'https://{req.host}/' }} catch {{}}")
    return urllib.request.urlopen(req, timeout=timeout)


def modrinth(path, body=None, params=None):
    url = API + path + ("?" + urllib.parse.urlencode(params) if params else "")
    req = urllib.request.Request(url, data=json.dumps(body).encode() if body else None,
                                 headers={"User-Agent": "mc-optimizer/1.0", "Content-Type": "application/json"})
    for attempt in range(3):
        try:
            with fetch(req, 20) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            if e.code != 429 and e.code < 500 or attempt == 2:
                raise
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            if attempt == 2:
                raise
        time.sleep(1 + attempt)


def exists_for(slugs, inst):
    """Those of `slugs` that have any build for this game and loader. One request instead of one per mod."""
    found = modrinth("projects", params={"ids": json.dumps(slugs)}) or []
    return {p["slug"] for p in found if inst["mc"] in p["game_versions"] and "fabric" in p["loaders"]}


def best_version(project, inst):
    """Newest stable build for this exact game version and loader, else the newest of any kind."""
    v = modrinth(f"project/{project}/version", params={"loaders": json.dumps(["fabric"]),
                                                       "game_versions": json.dumps([inst["mc"]])})
    return next((x for x in v or [] if x["version_type"] == "release"), (v or [None])[0])


def first_available(slugs, inst, exists):
    """`a|b` means: b does the same job, used when a has no build for this game version."""
    for slug in slugs.split("|"):
        v = best_version(slug, inst) if slug in exists else None
        if v:
            return dict(v, slug=slug)


def main_file(version):
    return next((f for f in version["files"] if f.get("primary")), version["files"][0])


# slug (or slug|fork), mod ids that mean it (or an equal) is already there, impact, what it does, needs
WANTED = [
    ("sodium", ["sodium", "optifabric", "optifine"], "high", "Rewrites how the world is drawn. The biggest FPS gain there is."),
    ("lithium", ["lithium"], "high", "Speeds up mobs, physics and block ticking without changing gameplay."),
    ("ferrite-core", ["ferritecore"], "high", "Cuts memory use, which matters with many mods."),
    ("entityculling", ["entityculling"], "high", "Skips mobs and chests that are hidden behind walls."),
    ("immediatelyfast", ["immediatelyfast"], "med", "Draws the HUD, text and items in bigger, cheaper batches."),
    ("moreculling", ["moreculling"], "med", "Skips hidden faces of leaves, item frames and paintings."),
    ("better-block-entities|ebe", ["betterblockentities", "enhancedblockentities"], "med", "Draws chests, signs and beds as normal blocks. Helps most in storage rooms and villages."),
    ("ixeris", ["ixeris"], "med", "Moves mouse and keyboard polling off the drawing thread. Helps when you turn fast with a gaming mouse."),
    ("particle-core", ["particle_core", "asyncparticles"], "med", "Skips particles you can't see."),
    ("modernfix|modernfix-mvus", ["modernfix"], "med", "Loads faster and uses less memory with many mods."),
    ("starlight|phosphor", ["starlight", "phosphor", "scalablelux", "moonrise"], "med", "Rewrites how light spreads. The old game versions are slow at this."),
    ("memoryleakfix", ["memoryleakfix"], "low", "Stops old versions from filling up memory over time."),
    ("lazydfu", ["lazydfu"], "low", "Starts the game faster."),
    ("krypton", ["krypton"], "low", "Makes network traffic cheaper. Helps on servers."),
    ("structure-layout-optimizer", ["structure_layout_optimizer"], "low", "Shortens the freeze when villages and other structures generate."),
    ("alternate-current", ["alternate-current", "alternate_current"], "low", "Makes redstone dust far cheaper."),
    ("dynamic-fps", ["dynamic_fps", "fpsreducer"], "low", "Lowers FPS while the game is in the background, so the laptop stays cool."),
    ("badoptimizations", ["badoptimizations"], "low", "Many small savings on the drawing thread."),
    ("clumps", ["clumps"], "low", "Merges XP orbs, which lag at mob farms."),
]
OUTGROWN = {"starlight|phosphor": (1, 20), "lazydfu": (1, 19, 4)}  # the game itself does this from here on
NAMES = {"ferrite-core": "FerriteCore", "entityculling": "Entity Culling", "immediatelyfast": "ImmediatelyFast", "moreculling": "MoreCulling",
         "modernfix": "ModernFix", "dynamic-fps": "Dynamic FPS", "badoptimizations": "BadOptimizations", "modernfix-mvus": "ModernFix", "ebe": "Enhanced Block Entities",
         "lazydfu": "LazyDFU", "memoryleakfix": "Memory Leak Fix"}


def online(inst, mods):
    """Updates and missing mods. Only file fingerprints, version and loader are sent."""
    result = dict(updates={}, projects=set(), missing=[], error=None)
    if not inst["mc"] or not inst["loader"]:
        if mods or not inst["mc"]:  # the plain game has no loader, which is not an error
            result["error"] = "Couldn't tell the game version or mod loader, so Modrinth was not checked."
        return result
    ids = installed_ids(mods)
    wanted = [w for w in WANTED if not any(i in ids for i in w[1]) and _ver(inst["mc"]) < OUTGROWN.get(w[0], (999,))]
    hashes = {m["sha1"]: m for m in mods}
    body = dict(hashes=list(hashes), algorithm="sha1")
    try:
        with concurrent.futures.ThreadPoolExecutor(8) as pool:
            now = pool.submit(modrinth, "version_files", body) if hashes else None
            new = pool.submit(modrinth, "version_files/update", dict(body, loaders=["fabric"], game_versions=[inst["mc"]])) if hashes else None
            exists = exists_for([s for w in wanted for s in w[0].split("|")], inst) if wanted else set()
            found = list(pool.map(lambda w: first_available(w[0], inst, exists), wanted))
            now, new = (now.result() if now else {}) or {}, (new.result() if new else {}) or {}
    except (OSError, ValueError) as e:
        result["error"] = f"Modrinth could not be reached ({type(e).__name__}). Missing mods and updates were not checked."
        return result
    result["projects"] = {v["project_id"] for v in now.values()}
    for h, v in new.items():
        if h in now and h in hashes and v["id"] != now[h]["id"] and v["date_published"] > now[h]["date_published"]:
            result["updates"][hashes[h]["file"]] = dict(version=v["version_number"], type=v["version_type"])
    result["missing"] = [(w, v) for w, v in zip(wanted, found) if v and v["project_id"] not in result["projects"]]
    return result


# ---------------------------------------------------------------- logs

def recent_logs(game, count=4):
    folder = game / "logs"
    if not folder.is_dir():
        return
    files = [f for f in folder.iterdir() if re.fullmatch(r"latest\.log|\d{4}-\d\d-\d\d-\d+\.log\.gz", f.name)]
    for f in sorted(files, key=lambda f: f.stat().st_mtime, reverse=True)[:count]:
        try:
            with (gzip.open(f) if f.suffix == ".gz" else open(f, "rb")) as h:
                yield h.read(8_000_000).decode("utf-8", "replace")
        except (OSError, EOFError):
            continue


def read_logs(game):
    log = dict(sessions=0, behind=0, memory=0, gpu=None, g1=False, incompatible=[], packs=collections.Counter(), errors=collections.Counter(), crashes=[])
    for text in recent_logs(game):
        log["sessions"] += 1
        log["behind"] += len(re.findall(r"Can't keep up!", text))
        log["memory"] += len(re.findall(r"OutOfMemoryError", text))
        log["g1"] |= "G1 Garbage collector detected" in text
        if not log["gpu"]:
            m = re.search(r"(?:OpenGL Renderer|GPU|Using graphics device): ([^\r\n(]+)", text)
            log["gpu"] = m[1].split("/PCIe")[0].strip() if m else None
        for m in re.finditer(r"incompatible [\w ]+ mod detected: \[([^\]]+)\]", text, re.I):
            if m[1] not in log["incompatible"]:
                log["incompatible"].append(m[1])
        log["packs"].update(re.findall(r"in pack [^\r\n]*[\\/]([^\\/\r\n]+\.zip)", text))
        log["errors"].update(m[:150] for m in re.findall(r"^((?:[\w$]+\.)+\w*(?:Exception|Error)[^\r\n]*)", text, re.M))
    crash = game / "crash-reports"
    if crash.is_dir():
        for f in sorted(crash.glob("*.txt"), key=lambda f: f.stat().st_mtime, reverse=True):
            if time.time() - f.stat().st_mtime < 14 * 86400:
                m = re.search(r"^Description: (.+)$", read_text(f), re.M)
                log["crashes"].append(m[1].strip() if m else f.name)
    return log


# ---------------------------------------------------------------- rules

def heap_target(ram_gb, mods, distant_horizons):
    """Memory for the game in MB: enough for the mods, never more than 45% of the PC."""
    need = 3 if mods <= 20 else 4 if mods <= 50 else 5 if mods <= 110 else 7 if mods <= 200 else 9
    need += 1 if distant_horizons else 0
    return int(max(2, min(need, ram_gb * 0.45 + 0.1)) * 2) * 512


def java_flags(java, ram_gb, threads, heap):
    """Pauseless collector where the PC can afford it, tuned G1 otherwise.
    Without the soft limit ZGC fills the whole heap before it cleans (measured: 4.8 GB, against 2.9 GB with it)."""
    if java >= 21 and ram_gb >= 15 and threads >= 8:
        return "-XX:+UseZGC" + (" -XX:+ZGenerational" if java < 24 else "") + (" -XX:+UseCompactObjectHeaders" if java >= 25 else "") + f" -XX:SoftMaxHeapSize={int(heap * 0.6 / 512) * 512}m"
    return "-XX:+UseG1GC -XX:MaxGCPauseMillis=50" if java >= 8 else ""


def flags_work(java_path, flags, heap):
    try:
        r = subprocess.run([str(java_path), f"-Xmx{heap}m", *flags.split(), "-version"], capture_output=True, timeout=20, creationflags=NO_WINDOW)
        return r.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def finding(id, group, impact, title, why, now="", to="", edits=None, install=None, disable=None, on=True):
    kind = "set" if edits else "install" if install else "disable" if disable else "note"
    return dict(id=id, group=group, impact=impact, title=title, why=why, now=str(now), to=str(to),
                kind=kind, edits=edits or [], install=install, disable=disable, on=on and kind != "note")


def edit(file, key, sep, value, section=None):
    return dict(file=str(file), key=key, sep=sep, value=value, section=section)


def number(text):
    try:
        return float(str(text).strip('"'))
    except ValueError:
        return None


def video_rules(inst, pc, ids):
    out, good = [], []
    file = inst["game"] / "options.txt"
    if not file.is_file():
        return out, good
    text, tier = read_text(file), pc["tier"]
    hz = max([g["hz"] or 0 for g in pc["gpus"]] or [0])
    far = [8, 10, 12, 16][tier]
    if "distanthorizons" in ids:
        far = min(far, 10)

    def high(limit):
        return lambda v: (number(v) or 0) > limit

    rules = [
        ("enableVsync", lambda v: v == "true", "false", "high", "Turn VSync off", f"VSync holds the game at your screen's {hz or 60} Hz and adds input delay. You may see slight tearing."),
        ("maxFps", lambda v: (number(v) or 260) < 260, "260", "med", "Remove the FPS cap", "The graphics chip draws as many frames as it can. A laptop will run warmer and louder."),
        ("renderDistance", high(far), str(far), "high", "Shorten render distance", "Each extra ring of chunks costs more than the last." + (" Distant Horizons draws the rest." if "distanthorizons" in ids else "")),
        ("simulationDistance", high(5 if tier == 0 else 8), "5" if tier == 0 else "8", "med", "Shorten simulation distance", "Fewer mobs, crops and machines tick far away from you."),
        ("graphicsMode", lambda v: v == "2", "1", "med", "Use Fancy, not Fabulous", "Fabulous adds extra passes for a small visual change."),
        ("improvedTransparency", lambda v: v == "true", "false", "med", "Turn improved transparency off", "It adds extra drawing passes for a small visual change."),
        ("useVbo", lambda v: v == "false", "true", "high", "Turn VBOs on", "The faster way to draw the world in 1.8 to 1.14. It is switched off."),
        ("renderClouds", lambda v: v.strip('"') == "true", "fast", "low", "Use flat clouds", "3D clouds cost FPS and look nearly the same."),
        ("particles", lambda v: v == "0", "1", "low", "Decrease particles", "Explosions, farms and potions get much cheaper."),
        ("entityShadows", lambda v: v == "true", "false", "low", "Turn entity shadows off", "Removes the round shadow under every mob."),
        ("entityDistanceScaling", high(1.0), "1.0", "med", "Normal entity distance", "Above 100% the game draws mobs you can barely see."),
        ("biomeBlendRadius", high(2), "2", "low", "Smaller biome blend", "Large blends slow down every chunk update."),
    ]
    names = dict(enableVsync="VSync off", maxFps="FPS cap removed", renderDistance="Render distance", simulationDistance="Simulation distance",
                 improvedTransparency="Improved transparency off", renderClouds="Clouds", particles="Particles", entityShadows="Entity shadows off",
                 entityDistanceScaling="Entity distance", biomeBlendRadius="Biome blend", graphicsMode="Graphics mode", useVbo="VBOs on")
    for key, bad, target, impact, title, why in rules:
        now = get_value(text, key, ":")
        if now is None:
            continue
        if bad(now):
            target = f'"{target}"' if now.startswith('"') else target  # old versions write words without quotes
            shown = {"true": "on", "false": "off"} | {"renderClouds": {"true": "3D", '"true"': "3D", "fast": "flat", '"fast"': "flat"}, "particles": {"0": "all", "1": "fewer", "2": "minimal"}, "graphicsMode": {"1": "Fancy", "2": "Fabulous"}}.get(key, {})
            if key == "entityDistanceScaling":
                shown.update({v: f"{number(v):.0%}" for v in (now, target)})
            out.append(finding("video." + key, "Video", impact, title, why, shown.get(now, now.strip('"')), "unlimited" if key == "maxFps" else shown.get(target, target.strip('"')), [edit(file, key, ":", target)]))
        else:
            good.append(f"{names[key]} ({'off' if 'false' in now else now.strip(chr(34))})" if not names[key].endswith(("off", "removed", " on")) else names[key])
    return out, good


# file, section, key, separator, "is it bad", target, group, impact, title, why
SODIUM_ON = [("animate_only_visible_textures", "Animate only visible textures"), ("use_entity_culling", "Skip hidden entities"),
             ("use_fog_occlusion", "Skip chunks hidden by fog"), ("use_block_face_culling", "Skip hidden block faces"),
             ("use_no_error_g_l_context", "Skip driver error checks"), ("use_no_error_context", "Skip driver error checks")]


def thread_rules(cfg, dh, text, pc, ids):
    """Distant Horizons raises itself to C2ME's thread count, so lowering one alone does nothing."""
    limit = max(2, pc["threads"] // 4)
    sec, edits, now = "common.multiThreading", [], 0
    own = number(get_value(text, "numberOfThreads", "=", sec)) or 0
    if own > limit:
        edits.append(edit(dh, "numberOfThreads", "= ", str(limit), sec))
        now = own
    c2me = cfg / "c2me.toml"
    if "c2me" in ids and c2me.is_file():
        value = get_value(read_text(c2me), "globalExecutorParallelism", "=")
        used = number(value) or pc["cores"] - 1  # what C2ME's "default" works out to on most PCs
        if value and used > limit:
            edits.append(edit(c2me, "globalExecutorParallelism", "= ", str(limit)))
            now = max(now, used)
    if (number(get_value(text, "threadRunTimeRatio", "=", sec)) or 0) > 0.5:
        edits.append(edit(dh, "threadRunTimeRatio", "= ", '"0.5"', sec))
    if not edits:
        return []
    return [finding("dh.threads", "Distant Horizons", "high", "Stop far terrain from hogging the processor",
                    "Its workers run flat out while land loads and starve the thread that draws your frames. Far land fills in more slowly.",
                    f"{now:.0f} threads" if now else "no rest", f"{limit} threads, half time", edits)]


def shader_rules(inst, pc, iris):
    """Many packs ship named quality profiles. Iris keeps the chosen options in <pack>.txt."""
    pack = get_value(iris, "shaderPack", "=")
    file = inst["game"] / "shaderpacks" / (pack or "")
    try:
        with zipfile.ZipFile(file) as z:
            props = z.read("shaders/shaders.properties").decode("utf-8", "replace")
            code = "\n".join(z.read(n).decode("utf-8", "replace") for n in z.namelist() if n.endswith((".glsl", ".fsh", ".vsh")))
    except (OSError, KeyError, zipfile.BadZipFile):
        return []
    want = ["POTATO", "LOW", "MEDIUM", "HIGH"][pc["tier"]]
    line = re.search(r"^[ \t]*profile\." + want + r"[ \t]*=[ \t]*([^\r\n]+)", props, re.M)
    options = [w.split("=", 1) for w in line[1].split()] if line else []
    if not options or any(len(o) != 2 for o in options):
        return []
    saved = Path(str(file) + ".txt")
    text = read_text(saved) if saved.is_file() else ""

    def current(key):  # Iris leaves out values that equal the pack's own default
        own = re.search(r"^[ \t]*(?:#define[ \t]+" + re.escape(key) + r"|const[ \t]+\w+[ \t]+" + re.escape(key) + r"[ \t]*=)[ \t]*([^\s;]+)", code, re.M)
        return get_value(text, key, "=") or (own and own[1])

    if all(current(k) == v for k, v in options):
        return []
    on = get_value(iris, "enableShaders", "=") == "true"
    return [finding("iris.profile", "Shaders", "high" if on else "med", f"Set {pack.rsplit('.', 1)[0].replace('_', ' ')} to {want.title()}",
                    "Looks nearly the same as the higher settings and runs faster. " + ("" if on else "Shaders are off now. Press K in the game to switch them on or off."),
                    "your own mix" if text else "the pack's default", want.title(), [edit(saved, k, "=", v) for k, v in options])]


def config_rules(inst, pc, ids):
    out, good, cfg = [], [], inst["game"] / "config"

    sodium = cfg / "sodium-options.json"
    if "sodium" in ids and sodium.is_file():
        text = read_text(sodium)
        off = [(k, label) for k, label in SODIUM_ON if get_value(text, f'"{k}"', ":") == "false"]
        for k, label in off:
            out.append(finding("sodium." + k, "Video", "med", f"Sodium: {label.lower()}", "A free saving that is switched off.", "off", "on", [edit(sodium, f'"{k}"', ": ", "true")]))
        if not off:
            good.append("Sodium's own savings all on")

    iris = cfg / "iris.properties"
    if "iris" in ids and iris.is_file():
        text = read_text(iris)
        if get_value(text, "enableShaders", "=") == "true":
            out.append(finding("iris.shaders", "Video", "high", "Turn shaders off", "Shaders often halve FPS or worse. Left unticked because it changes how the game looks.",
                               "on", "off", [edit(iris, "enableShaders", "=", "false")], on=False))
        elif get_value(text, "shaderPack", "=") and pc["tier"]:
            out.append(finding("iris.on", "Shaders", "low", "Play with shaders on", "Much nicer light, water and sky, but it costs most of the extra FPS. Press K in the game to switch.",
                               "off", "on", [edit(iris, "enableShaders", "=", "true")], on=False))

    if "iris" in ids and iris.is_file():
        out += shader_rules(inst, pc, read_text(iris))

    dh = cfg / "DistantHorizons.toml"
    if "distanthorizons" in ids and dh.is_file():
        text = read_text(dh)
        limit = [64, 96, 128, 256][pc["tier"]]
        sec = "client.advanced.graphics.quality"
        now = get_value(text, "lodChunkRenderDistanceRadius", "=", sec)
        if now and (number(now) or 0) > limit:
            out.append(finding("dh.radius", "Distant Horizons", "high", "Shorten the far view", f"Halving the radius leaves about a quarter of the far land to build, store and draw. {limit} chunks is still {limit * 16:,} blocks.",
                               f"{now} chunks", f"{limit} chunks", [edit(dh, "lodChunkRenderDistanceRadius", "= ", str(limit), sec)]))
        elif now:
            good.append(f"Distant Horizons radius ({now})")
        out += thread_rules(cfg, dh, text, pc, ids)

    flow = cfg / "reflowing-client.properties"
    if "streamsreflowing" in ids and flow.is_file():
        text = read_text(flow)
        edits = [edit(flow, k, "=", str(lim)) for k, lim in (("maxStreamParticlesPerTick", 250), ("streamParticleScanRadius", 128))
                 if (number(get_value(text, k, "=")) or 0) > lim]
        if edits:
            now = " / ".join(str(get_value(text, e["key"], "=")) for e in edits)
            out.append(finding("streams.particles", "Video", "med", "Calm Streams Reflowing's spray", "It may add up to 1,000 water particles every tick and looks 512 blocks around for waterfalls. Streams look the same up close.",
                               now, " / ".join(e["value"] for e in edits), edits))
    return out, good


def java_rules(inst, pc, ids, mod_count):
    out, good = [], []
    dh = "distanthorizons" in ids
    want = heap_target(pc["ramGb"], mod_count, dh)
    if inst["kind"] != "prism":
        out.append(finding("java.manual", "Memory and Java", "med", f"Give the game {want / 1024:g} GB", f"Set this in your launcher's Java settings: -Xmx{want}m. This tool only changes memory for Prism instances.", "", f"{want / 1024:g} GB"))
        return out, good
    file = inst["root"] / "instance.cfg"
    cfg, glob = ini_file(file), ini_file(APPDATA / "PrismLauncher/prismlauncher.cfg")

    def value(key, override):
        own = get_value(cfg, override, "=", "General") == "true"
        return (get_value(cfg, key, "=", "General") if own else get_value(glob, key, "=")) or ""

    if value("JavaArchitecture", "OverrideJavaLocation") == "32":
        out.append(finding("java.bits", "Memory and Java", "high", "Use 64-bit Java", "This instance uses 32-bit Java, which can't give the game more than about 1.5 GB. Pick a 64-bit one in Prism's Java settings, then scan again."))
        return out, good
    heap = int(number(value("MaxMemAlloc", "OverrideMemory")) or 4096)
    if heap > max(want * 1.25, pc["ramGb"] * 1024 * 0.5) or heap < want * 0.8:
        why = (f"The PC has {pc['ramGb']:.0f} GB in total. A limit this high lets the game push Windows into using the disk as memory, which causes stutter."
               if heap > want else f"{mod_count} mods need more room, or Java keeps stopping to clean up.")
        out.append(finding("java.memory", "Memory and Java", "high", "Set the game's memory", why, f"{heap / 1024:.1f} GB", f"{want / 1024:g} GB",
                           [edit(file, "OverrideMemory", "=", "true", "General"), edit(file, "MaxMemAlloc", "=", str(want), "General"),
                            edit(file, "MinMemAlloc", "=", str(min(2048, want)), "General")]))
    else:
        good.append(f"Memory limit ({heap / 1024:.1f} GB)")

    java_path = Path(value("JavaPath", "OverrideJavaLocation").strip('"') or "missing")
    if not java_path.is_absolute():
        java_path = APPDATA / "PrismLauncher" / java_path
    version = value("JavaVersion", "OverrideJavaLocation")
    major = int(re.match(r"(?:1\.)?(\d+)", version)[1]) if re.match(r"\d", version) else 0
    args = value("JvmArgs", "OverrideJavaArgs").strip('"')
    if re.search(r"-XX:\+Use\w+GC", args):
        good.append("Java already has a collector chosen: " + re.search(r"Use\w+GC", args)[0])
    else:
        flags = java_flags(major, pc["ramGb"], pc["threads"], want)
        console = java_path.with_name("java.exe")
        if flags and flags_work(console, flags, want):
            why = "Java stops the game for a moment each time it cleans up memory. This cleaner works while the game keeps running, so there are fewer stutters."
            if inst["log"]["g1"]:
                why += " Distant Horizons asks for it in your log."
            out.append(finding("java.gc", "Memory and Java", "high", "Use a smoother memory cleaner" if "ZGC" in flags else "Tune Java's memory cleaner", why, "G1, the default" if major > 8 else "Java 8's default", "ZGC" if "ZGC" in flags else "G1, shorter pauses",
                               [edit(file, "OverrideJavaArgs", "=", "true", "General"), edit(file, "JvmArgs", "=", f'"{(args + " " + flags).strip()}"', "General")]))
    inst["javaPath"] = str(java_path)
    return out, good


OVERLAPS = [
    ({"sodium", "optifabric"}, "Sodium and OptiFine both replace the renderer. Keep Sodium."),
    ({"distanthorizons", "voxy"}, "Distant Horizons and Voxy both draw far terrain. Keep one."),
    ({"distanthorizons", "bobby"}, "Distant Horizons and Bobby both show far chunks. Keep one."),
    ({"entityculling", "optifabric"}, "OptiFine has its own culling that clashes with Entity Culling."),
    ({"betterblockentities", "enhancedblockentities"}, "Both redraw chests and signs. Keep one."),
    ({"particle_core", "asyncparticles"}, "Both replace particle drawing. Keep one."),
    ({"moonrise", "c2me"}, "Moonrise and C2ME both replace the chunk system. Keep one."),
]


def mod_rules(inst, mods, net):
    out, good = [], []
    ids = installed_ids(mods)
    seen = collections.defaultdict(list)
    for m in mods:
        if m["on"] and m["id"]:
            seen[m["id"]].append(m["file"])
        if m.get("broken"):
            out.append(finding("mods.broken." + m["file"], "Mods", "high", f"{m['file']} is damaged", "The file can't be opened. Download it again."))
    if not inst["loader"]:
        out.append(finding("mods.loader", "Mods", "high", "Add a mod loader", "Performance mods give the biggest gains, and they need one. Fabric (fabricmc.net) has the most of them. OptiFine is the alternative on old versions."))
    for i, files in seen.items():
        if len(files) > 1:
            out.append(finding("mods.twice." + i, "Mods", "high", f"{i} is installed twice", "Remove the older file: " + ", ".join(files)))
    chunky = next((m for m in mods if m["on"] and m["id"] == "chunky"), None)
    # newer Distant Horizons only; it says so in the log, so the rule goes quiet if they ever fix it
    told = not inst["log"]["sessions"] or "Chunky" in inst["log"]["incompatible"]
    if chunky and {"distanthorizons", "c2me"} <= ids.keys() and told:
        out.append(finding("mods.chunky", "Mods", "high", "Switch Chunky off until you need it",
                           "While Chunky is installed, Distant Horizons ignores its own thread limit and floods the processor. Chunky only pre-generates worlds. Switch it back on in your launcher for that.",
                           "on", "off", disable=chunky["file"]))
    for pair, why in OVERLAPS:
        if pair <= ids.keys():
            out.append(finding("mods.overlap." + "+".join(sorted(pair)), "Mods", "high", "Two mods do the same job", why))
    for (_, _, impact, what), v in net["missing"]:
        slug = v["slug"]
        stable, old = v["version_type"] == "release", _ver(inst["mc"]) < (1, 16)
        if not stable:
            what += f" Only a test build ({v['version_type']}) exists for {inst['mc']}, so it is left unticked."
        elif old:
            what += " Modpacks for old versions differ a lot, so it is left unticked. Try such mods one at a time."
        out.append(finding("install." + slug, "Mods", impact, f"Add {NAMES.get(slug) or slug.replace('-', ' ').title()}", what, "not installed", v["version_number"],
                           install=v, on=stable and not old))
    return out, good


def pc_rules(inst, pc, log):
    out, good = [], []
    fast = next((g for g in pc["gpus"] if not g["integrated"]), None)
    if log["gpu"] and fast:
        if is_integrated(log["gpu"]):
            out.append(finding("pc.gpu", "Windows", "high", f"The game runs on {log['gpu']}", f"Your {fast['name']} is idle. Windows Settings > System > Display > Graphics: add {inst.get('javaPath') or 'javaw.exe'} and choose High performance."))
        else:
            good.append(f"The game runs on the {log['gpu']}")
    java = (inst.get("javaPath") or "").replace("/", "\\").lower()
    if fast and java and any(g["integrated"] for g in pc["gpus"]) and not any(p.lower() == java and "=2" in v for p, v in pc["gpuPrefs"].items()):
        out.append(finding("pc.pref", "Windows", "low", "Pin the game to the fast graphics chip", f"It works now, but Windows is choosing by itself. Settings > System > Display > Graphics: add {inst['javaPath']} and choose High performance."))
    watts = pc.get("gpuWatts")
    if watts and watts[0] < watts[1] * 0.8:
        out.append(finding("pc.watts", "Windows", "high", "Give the graphics chip its full power", "The laptop holds it back right now. Choose the performance mode in the maker's app (OMEN Gaming Hub, Armoury Crate, Vantage and so on) while plugged in. This matters most with shaders on.",
                           f"{watts[0]:.0f} W", f"up to {watts[1]:.0f} W"))
    if any(b == 1 for b in pc["battery"]):
        out.append(finding("pc.battery", "Windows", "high", "Plug the laptop in", "On battery the processor and graphics chip run at a fraction of their speed."))
    if "381b4222" in pc["plan"]:
        out.append(finding("pc.plan", "Windows", "med", "Use the best performance power mode", "Windows is on Balanced. Settings > System > Power: set Power mode to Best performance while plugged in."))
    if pc["gameMode"] == 0:
        out.append(finding("pc.gamemode", "Windows", "low", "Turn Game Mode on", "Settings > Gaming > Game Mode. It holds back updates and background work while you play."))
    skip = {"javaw", "java", "Memory Compression", "svchost", "MsMpEng", "explorer", "dwm", "System", "powershell", "python", "pythonw"}
    big = [t for t in pc["top"] if t["name"] not in skip and t["mb"] >= 300][:4]
    if big and (pc["freeGb"] < 4 or sum(t["mb"] for t in big) > pc["ramGb"] * 1024 * 0.2):
        out.append(finding("pc.apps", "Windows", "med" if pc["freeGb"] < 4 else "low", "Close big apps before playing", "Using the most memory now: " + ", ".join(f"{t['name']} {t['mb'] / 1024:.1f} GB" for t in big) + ".", f"{pc['freeGb']:.1f} GB free"))
    return out, good


def log_rules(log):
    out, good = [], []
    if not log["sessions"]:
        return out, good
    n = f"the last {log['sessions']} sessions"
    if log["memory"]:
        out.append(finding("log.memory", "Logs", "high", "The game ran out of memory", f"Found {log['memory']} times in {n}."))
    if log["crashes"]:
        out.append(finding("log.crash", "Logs", "high", f"{len(log['crashes'])} crash reports in two weeks", "Newest: " + log["crashes"][0]))
    if log["behind"] >= 3:
        out.append(finding("log.behind", "Logs", "med", "The world can't keep up", f"The game logged this {log['behind']} times in {n}. Lower simulation distance or thin out mob farms."))
    clash = [m for m in log["incompatible"] if m != "Chunky"]  # Chunky has its own rule
    if clash:
        out.append(finding("log.incompatible", "Logs", "low", "Mods that clash a little", "Distant Horizons warns about: " + ", ".join(clash) + "."))
    for pack, count in log["packs"].items():
        if count >= 50:
            out.append(finding("log.pack." + pack, "Logs", "low", "A resource pack fills the log", f"{pack} caused {count} warnings in {n}. It slows loading, not FPS."))
    for err, count in log["errors"].most_common(2):
        if count >= 50:
            out.append(finding("log.error." + err[:40], "Logs", "low", "The same error keeps repeating", f"{count} times in {n}: {err}"))
    if not (log["memory"] or log["crashes"] or log["behind"]):
        good.append(f"No crashes, memory errors or world lag in {n}")
    return out, good


def scan(path, pc=None):
    inst = open_instance(path)
    with concurrent.futures.ThreadPoolExecutor(3) as pool:
        f_pc = pool.submit(read_pc) if pc is None else None
        f_log = pool.submit(read_logs, inst["game"])
        mods = read_mods(inst["game"])
        net = online(inst, mods)
        pc = f_pc.result() if f_pc else pc
        inst["log"] = log = f_log.result()
    ids = installed_ids(mods)
    count = sum(m["on"] for m in mods)
    found, good = [], []
    for part in (java_rules(inst, pc, ids, count), video_rules(inst, pc, ids), config_rules(inst, pc, ids),
                 mod_rules(inst, mods, net), pc_rules(inst, pc, log), log_rules(log)):
        found += part[0]
        good += part[1]
    found.sort(key=lambda f: ("high", "med", "low").index(f["impact"]))
    if mods and not net["error"] and not net["updates"]:
        good.append(f"All {len(mods)} mods up to date")
    return dict(instance=inst, pc=pc, mods=mods, updates=net["updates"], netError=net["error"], projects=net["projects"],
                findings=found, good=good, undo=bool(last_backup(inst)))


# ---------------------------------------------------------------- apply

def download(version, shared):
    """`shared` remembers files for one apply: several mods often need the same library at the same moment."""
    f = main_file(version)
    name = f["filename"]
    if urllib.parse.urlparse(f["url"]).hostname != "cdn.modrinth.com" or not f["url"].startswith("https://"):
        raise UserError(f"{name}: unexpected download address, skipped.")
    if not re.fullmatch(r"[^\\/:*?\"<>|\x00-\x1f]+\.jar", name):
        raise UserError("A download had an unsafe file name and was skipped.")
    entry = shared.setdefault(f["url"], dict(lock=threading.Lock()))
    with entry["lock"]:
        if "data" not in entry:
            with fetch(urllib.request.Request(f["url"], headers={"User-Agent": "mc-optimizer/1.0"}), 60) as r:
                entry["data"] = r.read()
    data = entry["data"]
    if hashlib.sha512(data).hexdigest() != f["hashes"]["sha512"]:
        raise UserError(f"{name}: the download was damaged (checksum differs), skipped.")
    return name, data


def built_in(inst):
    """What the loader itself brings along, so mods may ask for it without it being in the mods folder."""
    ids = {"java", "fabric"}
    if satisfies(inst["loaderVersion"] or "0", ">=0.15"):
        ids.add("mixinextras")
    return ids


def problems(new, have, inst):
    """Why the mods in `new` can't join the ids in `have`. Empty list means fine."""
    ready = built_in(inst)
    world = dict(have, minecraft=inst["mc"], fabricloader=inst["loaderVersion"] or "0")
    for m in new:
        world.update(m["provides"])
        world[m["id"]] = m["version"]
    bad = []
    for m in new:
        for dep, pred in m["depends"].items():
            if dep in ready:
                continue
            if dep not in world:
                bad.append(f"{m['name']} needs {dep}")
            elif not satisfies(world[dep], pred):
                bad.append(f"{m['name']} needs {dep} {pred}, found {world[dep]}")
        for other, pred in m["breaks"].items():
            if other in world and satisfies(world[other], pred):
                bad.append(f"{m['name']} clashes with {other}")
    return bad


# mods that need these don't always say so on Modrinth: id inside the jar -> project
LIBRARIES = {"cloth-config": "cloth-config", "cloth-config2": "cloth-config", "fabric-api": "fabric-api",
             "fabric-language-kotlin": "fabric-language-kotlin", "architectury": "architectury-api", "yet_another_config_lib_v3": "yacl"}


def fetch_mod(version, result, staging, shared):
    """Download one mod and whatever it requires into `staging`. Returns read_mod() dicts."""
    inst, todo, got, mods = result["instance"], [version], set(), []
    while todo:
        v = todo.pop()
        if not v:
            raise UserError("a mod it needs has no build for this game version")
        if v["project_id"] in got:
            continue
        got.add(v["project_id"])
        name, data = download(v, shared)
        (staging / name).write_bytes(data)
        mods.append(read_mod(staging / name))
        known = installed_ids(result["mods"] + mods)
        todo += [best_version(LIBRARIES[d], inst) for d in mods[-1]["depends"] if d in LIBRARIES and d not in known
                 and not any(x["dependency_type"] == "required" for x in v["dependencies"])]
        for d in v["dependencies"]:
            if d["dependency_type"] == "incompatible" and d["project_id"] in result["projects"]:
                raise UserError("its makers say it clashes with a mod you have")
            if d["dependency_type"] == "required" and d["project_id"] and d["project_id"] not in result["projects"] | got:
                todo.append(best_version(d["project_id"], inst))
    return mods


def apply(result, chosen, say=print, folder=None):
    """`folder`: where to keep the undo record of a test copy, which nothing else has open."""
    inst = result["instance"]
    busy = running(inst) if not folder else []
    if busy:
        raise UserError("Close " + " and ".join(busy) + " first. Open programs would overwrite these changes.")
    picks = [f for f in result["findings"] if f["id"] in chosen and f["kind"] != "note"]
    if not picks:
        raise UserError("Nothing is ticked.")
    name = re.sub(r"[^A-Za-z0-9._-]", "_", inst["name"])
    while not folder:
        folder = BACKUPS / f"{name}-{time.strftime('%Y%m%d-%H%M%S')}"
        if folder.exists():  # names go by the second, and undo sorts by them
            folder = time.sleep(0.1)
    folder.mkdir(parents=True)
    record = dict(root=str(inst["root"]), time=time.time(), edits=[], added=[], created=[], disabled=[], undone=False)
    notes = []

    def save():
        write_text(folder / "record.json", json.dumps(record, indent=1))

    # Settings: back up each file whole, then change single values
    texts = {}
    for f in picks:
        for e in f["edits"]:
            if e["file"] not in texts:
                src = Path(e["file"])
                if src.exists():
                    shutil.copy2(src, folder / f"{len(texts)}-{src.name}")
                    texts[e["file"]] = read_text(src)
                else:
                    record["created"].append(e["file"])
                    texts[e["file"]] = ""
            old = get_value(texts[e["file"]], e["key"], e["sep"].strip(), e["section"])
            texts[e["file"]] = set_value(texts[e["file"]], e["key"], e["sep"] if old is None else e["sep"].strip(), e["value"], e["section"])
            record["edits"].append(dict(e, old=old))
    save()  # the record exists before the first real file changes, so undo always works
    for file, text in texts.items():
        write_text(file, text)

    # Mods to switch off: renamed the way launchers do it, so they can be switched on there too
    for f in picks:
        if f["disable"]:
            src = inst["game"] / "mods" / f["disable"]
            record["disabled"].append(str(src))
            save()
            os.rename(src, str(src) + ".disabled")

    # Mods: download aside, check, then move in
    have = installed_ids(result["mods"])
    staging = folder / "staging"
    installs = [f for f in picks if f["install"]]
    added_projects = 0

    def get(n):  # a folder per mod, as two of them may bring the same library
        (staging / str(n)).mkdir(parents=True)
        return fetch_mod(installs[n]["install"], result, staging / str(n), shared)
    pool, shared = concurrent.futures.ThreadPoolExecutor(6), {}
    downloads = [pool.submit(get, n) for n in range(len(installs))]
    try:
        for n, f in enumerate(installs):  # downloaded together, but checked and moved in one by one
            say(f"Downloading {f['title'][4:]} ({n + 1} of {len(installs)})")
            try:
                got = {a["sha1"] for a in record["added"]}
                new = [m for m in downloads[n].result() if m["sha1"] not in got and m["id"] not in have]
                bad = problems(new, have, inst)
                for m in result["mods"]:  # installed mods may refuse the new one
                    if m["on"]:
                        bad += [f"{m['name']} clashes with {x['name']}" for x in new if x["id"] in m["breaks"] and satisfies(x["version"], m["breaks"][x["id"]])]
                if bad:
                    raise UserError("; ".join(bad))
                (inst["game"] / "mods").mkdir(exist_ok=True)
                for m in new:
                    dest = inst["game"] / "mods" / m["file"]
                    if dest.exists():
                        raise UserError(f"{m['file']} already exists")
                    record["added"].append(dict(file=str(dest), sha1=m["sha1"]))
                    save()
                    shutil.move(str(staging / str(n) / m["file"]), dest)
                    have.update(m["provides"])
                    have[m["id"]] = m["version"]
                added_projects += 1
            except (UserError, OSError, ValueError, KeyError) as e:
                notes.append(f"{f['title'][4:]} was not added: {e}")
    finally:  # also when the user stops a test: nothing may still be downloading into a deleted folder
        pool.shutdown(cancel_futures=True)
        shutil.rmtree(staging, ignore_errors=True)
    return dict(settings=len(picks) - len(installs),  # switching a mod off counts as a setting
                mods=added_projects, notes=notes, backup=str(folder))


# ---------------------------------------------------------------- undo

def last_backup(inst):
    if not BACKUPS.is_dir():
        return None
    for d in sorted(BACKUPS.iterdir(), key=lambda d: d.name[-15:], reverse=True):
        try:
            r = json.loads(read_text(d / "record.json"))
        except (OSError, ValueError):
            continue
        if r["root"] == str(inst["root"]) and not r["undone"]:
            return d, r
    return None


def undo(inst):
    """Put back the newest set of changes. Values you changed yourself since then stay."""
    busy = running(inst)
    if busy:
        raise UserError("Close " + " and ".join(busy) + " first.")
    found = last_backup(inst)
    if not found:
        raise UserError("There is nothing to undo.")
    return revert(*found)


def revert(folder, record):
    notes, back = [], 0
    for e in reversed(record["edits"]):
        try:
            text = read_text(e["file"])
        except OSError:
            notes.append(f"{Path(e['file']).name} is gone, so {e['key']} was skipped.")
            continue
        now = get_value(text, e["key"], e["sep"].strip(), e["section"])
        if now == e["old"]:
            continue
        if now != e["value"]:
            notes.append(f"{e['key']} was changed since, so it was left alone.")
            continue
        write_text(e["file"], set_value(text, e["key"], e["sep"].strip(), e["old"], e["section"]))
        back += 1
    for f in record["disabled"]:
        if Path(f + ".disabled").is_file() and not Path(f).exists():
            os.rename(f + ".disabled", f)
            back += 1
    for f in map(Path, record["created"]):
        # delete a file this tool made only if nothing but comments is left in it
        if f.is_file() and all(not line.strip() or line.startswith("#") for line in read_text(f).splitlines()):
            f.unlink()
    moved = 0
    for a in record["added"]:
        f = Path(a["file"])
        if f.is_file() and hashlib.sha1(f.read_bytes()).hexdigest() == a["sha1"]:
            (folder / "removed-mods").mkdir(exist_ok=True)
            shutil.move(str(f), folder / "removed-mods" / f.name)
            moved += 1
        else:
            notes.append(f"{f.name} was changed or removed since, so it was left alone.")
    record["undone"] = True
    write_text(folder / "record.json", json.dumps(record, indent=1))
    return dict(settings=back, mods=moved, notes=notes)
