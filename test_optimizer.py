"""Run with: python -m unittest -v     (no internet or real instance needed)"""
import concurrent.futures
import hashlib
import io
import json
import os
import shutil
import ssl
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from unittest import mock

import app
import optimizer as o

PC = dict(model="Test", cpu="CPU", cores=16, threads=24, ram=0, free=0, ramGb=15.7, freeGb=4.0, tier=2, battery=[2], plan="", gameMode=1, gpuPrefs={}, top=[],
          gpus=[dict(name="NVIDIA GeForce RTX 4060", vramGb=8, integrated=False, hz=None), dict(name="Intel(R) UHD Graphics", vramGb=0, integrated=True, hz=144)])
OPTIONS = 'version:5023\r\nenableVsync:true\r\nmaxFps:150\r\nrenderDistance:8\r\nrenderClouds:"false"\r\nkey_key.jump:key.keyboard.space\r\nresourcePacks:["file/Low\u00a78.zip"]\r\n'
DH = '''[common]
\t[common.multiThreading]
\t\t# numberOfThreads = 99
\t\tnumberOfThreads = 12
\t\tthreadRunTimeRatio = "1.0"
[client]
\t[client.advanced.graphics.quality]
\t\tlodChunkRenderDistanceRadius = 256
'''


def jar(id, version="1.0", **extra):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("fabric.mod.json", json.dumps(dict(id=id, version=version, name=id.title(), **extra)))
    return b.getvalue()


def modrinth_version(project, data, deps=(), kind="release"):
    return dict(id="v-" + project, project_id=project, version_number="1.0", version_type=kind, date_published="2026-01-01",
                dependencies=[dict(project_id=d, dependency_type="required") for d in deps],
                files=[dict(primary=True, filename=project + ".jar", url=f"https://cdn.modrinth.com/{project}.jar", hashes=dict(sha512=hashlib.sha512(data).hexdigest()))])


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.root = self.dir / "inst"
        self.game = self.root / "minecraft"
        (self.game / "mods").mkdir(parents=True)
        (self.game / "config").mkdir()
        self.write(self.root / "instance.cfg", "[General]\nname=Test\nOverrideMemory=true\nMaxMemAlloc=10112\nMinMemAlloc=512\nJvmArgs=\nOverrideJavaArgs=false\nOverrideJavaLocation=true\nJavaPath=C:/java/bin/javaw.exe\nJavaVersion=25.0.1\n\n[UI]\nx=1\n")
        self.write(self.root / "mmc-pack.json", json.dumps(dict(components=[dict(uid="net.minecraft", version="26.3"), dict(uid="net.fabricmc.fabric-loader", version="0.20.1")])))
        self.write(self.game / "options.txt", OPTIONS)
        self.write(self.game / "config/DistantHorizons.toml", DH)
        (self.game / "mods/dh.jar").write_bytes(jar("distanthorizons"))
        self.versions, self.files = {}, {}
        for p in (mock.patch.object(o, "BACKUPS", self.dir / "backups"), mock.patch.object(o, "running", lambda i: self.busy),
                  mock.patch.object(o, "flags_work", lambda *a: True), mock.patch.object(o, "modrinth", self.fake_modrinth),
                  mock.patch.object(o, "APPDATA", self.dir / "appdata"), mock.patch.object(o, "download", self.fake_download)):
            p.start()
            self.addCleanup(p.stop)
        self.busy = []

    def write(self, path, text):
        with open(path, "w", encoding="utf-8", newline="") as f:
            f.write(text)

    def publish(self, project, data, **k):
        self.versions[project] = modrinth_version(project, data, **k)
        self.files[project + ".jar"] = data

    def fake_modrinth(self, path, body=None, params=None):
        if path.startswith("version_files"):
            return {}
        if path == "projects":
            return [dict(slug=s, game_versions=["26.3"], loaders=["fabric"]) for s in self.versions]
        if path.startswith("version/"):
            return next(v for v in self.versions.values() if v["id"] == path[8:])
        v = self.versions.get(path.split("/")[1])
        return [v] if v else None

    def fake_download(self, version, shared):
        name = version["files"][0]["filename"]
        return name, self.files[name]

    def scan(self):
        return o.scan(self.root, PC)

    def ids(self, r):
        return {f["id"]: f for f in r["findings"]}

    def tree(self):
        return {str(p.relative_to(self.root)): p.read_bytes() for p in self.root.rglob("*") if p.is_file()}


class Text(unittest.TestCase):
    def test_section_and_comment_are_respected(self):
        t = o.set_value(DH, "numberOfThreads", "=", "6", "common.multiThreading")
        self.assertIn("# numberOfThreads = 99", t)
        self.assertIn("\t\tnumberOfThreads = 6\n", t)
        self.assertIsNone(o.get_value(DH, "numberOfThreads", "=", "client"))
        self.assertEqual(t.replace("numberOfThreads = 6", "numberOfThreads = 12"), DH)

    def test_only_the_value_changes(self):
        t = o.set_value(OPTIONS, "enableVsync", ":", "false")
        self.assertEqual(t, OPTIONS.replace("enableVsync:true", "enableVsync:false"))

    def test_json_keeps_commas(self):
        t = '{\n  "a": false,\n  "b": false\n}'
        self.assertEqual(json.loads(o.set_value(o.set_value(t, '"a"', ":", "true"), '"b"', ":", "true")), dict(a=True, b=True))

    def test_missing_key_is_added_and_removed(self):
        t = o.set_value("[General]\na=1\n[UI]\nx=1\n", "JvmArgs", "=", '"-X"', "General")
        self.assertEqual(o.get_value(t, "JvmArgs", "=", "General"), '"-X"')
        self.assertEqual(o.set_value(t, "JvmArgs", "=", None, "General"), "[General]\na=1\n[UI]\nx=1\n")

    def test_empty_value_does_not_swallow_the_next_line(self):
        t = o.set_value("[General]\nJvmArgs=\nb=2\n", "JvmArgs", "=", "x", "General")
        self.assertEqual(t, "[General]\nJvmArgs=x\nb=2\n")

    def test_versions(self):
        for v, p, want in (("26.3", "~26.3-", True), ("26.3", "26.3.x", True), ("26.3", ">=26.3 <26.4", True), ("26.4", ">=26.3 <26.4", False), ("26.3", "=26.3", True),
                           ("0.20.1", ">=0.19.5", True), ("0.18", ">=0.19.5", False), ("1.0", "*", True), ("0.9.4+mc26.3", ["0.9.2", "0.9.4"], True),
                           ("4.9", "<5.0.0-beta.1", True), ("5.1", "<5.0.0", False), ("1.14.4+kotlin.2.5.0", ">=1.13.9+kotlin.2.3.10", True)):
            self.assertEqual(o.satisfies(v, p), want, (v, p))


def archive(files):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    return b.getvalue()


class AllVersions(Base):
    """Mod files, settings and launchers of every age."""

    def read(self, files):
        path = self.dir / "x.jar"
        path.write_bytes(archive(files))
        return o.read_mod(path)

    def test_an_odd_description_is_not_a_damaged_file(self):
        for files in ({"mcmod.info": "[]"}, {"fabric.mod.json": "{oops"}, {"fabric.mod.json": "[1]"}, {"readme.txt": ""}):
            m = self.read(files)
            self.assertNotIn("broken", m)
            self.assertIsNone(m["id"])
        self.assertEqual(self.read({"optifine/Installer.class": ""})["id"], "optifine")

    def test_other_loaders_are_hidden_and_refused(self):
        for uid, name in (("net.minecraftforge", "Forge"), ("net.neoforged", "NeoForge"), ("org.quiltmc.quilt-loader", "Quilt")):
            self.write(self.root / "mmc-pack.json", json.dumps(dict(components=[dict(uid="net.minecraft", version="1.20.1"), dict(uid=uid, version="1")])))
            with self.assertRaisesRegex(o.UserError, f"uses {name}. .* only works with Fabric"):
                o.open_instance(self.root)
            self.assertNotIn(self.root, [i["root"] for i in o.find_instances()])

    def test_launcher_version_names(self):
        for name, want in (("fabric-loader-0.18.1-1.21.10", ("1.21.10", "fabric", "0.18.1")), ("1.12.2-forge-14.23.5.2859", ("1.12.2", "forge", None)),
                           ("quilt-loader-0.29-1.21.1", (None, "quilt", None)), ("1.8.9", ("1.8.9", None, None)), ("26.3", ("26.3", None, None)),
                           ("1.21.10-OptiFine_HD_U_J7_pre4", ("1.21.10", None, None)), ("latest-release", (None, None, None))):
            self.assertEqual(o.from_version_name(name), want)

    def test_logs_and_curseforge(self):
        game = self.dir / "profile"
        (game / "logs").mkdir(parents=True)
        for line, want in (("Loading Minecraft 1.20.1 with Fabric Loader 0.16.9", ("1.20.1", "fabric", "0.16.9")),
                           ("Loading Minecraft 1.20.1 with Quilt Loader 0.26.0", ("1.20.1", "quilt", "0.26.0")),
                           ("args [--launchTarget, forgeclient, --fml.forgeVersion, 47.2.0, --fml.mcVersion, 1.20.1]", (None, "forge", None)),
                           ("args [--fml.neoForgeVersion, 21.1.90, --fml.mcVersion, 1.21.1]", (None, "forge", None)),
                           ("Forge Mod Loader version 14.23.5.2859 for Minecraft 1.12.2 loading", (None, "forge", None))):
            self.write(game / "logs/latest.log", "[main/INFO]: " + line + "\n")
            i = o.plain_instance(game, "p")
            self.assertEqual((i["mc"], i["loader"], i["loaderVersion"]), want)
        self.write(game / "minecraftinstance.json", '{"gameVersion": "1.19.2", "baseModLoader": {"name": "fabric-0.16.9-1.19.2"}}')
        i = o.plain_instance(game, "p")
        self.assertEqual((i["mc"], i["loader"], i["loaderVersion"]), ("1.19.2", "fabric", "0.16.9"))

    def test_old_settings_keep_their_own_spelling(self):
        self.write(self.game / "options.txt", "renderClouds:true\nuseVbo:false\n")
        o.apply(self.scan(), {"video.renderClouds", "video.useVbo"}, lambda t: None)
        self.assertEqual(o.read_text(self.game / "options.txt"), "renderClouds:fast\nuseVbo:true\n")
        self.write(self.game / "options.txt", 'renderClouds:"true"\n')
        o.apply(self.scan(), {"video.renderClouds"}, lambda t: None)
        self.assertEqual(o.read_text(self.game / "options.txt"), 'renderClouds:"fast"\n')

    def test_no_loader_gets_advice_instead_of_mods(self):
        self.write(self.root / "mmc-pack.json", json.dumps(dict(components=[dict(uid="net.minecraft", version="1.8.9")])))
        self.publish("sodium", jar("sodium"))
        for m in (self.game / "mods").iterdir():
            m.unlink()
        r = self.scan()
        f = self.ids(r)
        self.assertIsNone(r["netError"])
        self.assertIn("mods.loader", f)
        self.assertFalse([i for i in f if i.startswith("install.")])


class Rules(Base):
    def test_heap(self):
        self.assertEqual(o.heap_target(15.7, 65, True), 6144)
        self.assertEqual(o.heap_target(7.8, 150, True), 3584)
        self.assertEqual(o.heap_target(63, 10, False), 3072)
        self.assertGreaterEqual(o.heap_target(3.9, 200, True), 1536)

    def test_which_graphics_are_built_in(self):
        for name, want in (("Intel(R) UHD Graphics", True), ("Intel(R) Arc(TM) Graphics", True), ("Intel(R) Arc(TM) A770 Graphics", False), ("AMD Radeon(TM) Graphics", True),
                           ("AMD Radeon 780M Graphics", True), ("AMD Radeon RX 6700M", False), ("AMD Radeon RX 7800 XT", False), ("NVIDIA GeForce GTX 1650", False)):
            self.assertEqual(o.is_integrated(name), want, name)

    def test_java_flags(self):
        self.assertIn("ZGenerational", o.java_flags(21, 16, 16, 6144))
        self.assertNotIn("ZGenerational", o.java_flags(25, 16, 16, 6144))
        self.assertIn("G1", o.java_flags(21, 8, 16, 4096))
        self.assertIn("G1", o.java_flags(8, 32, 16, 4096))

    def test_finds_the_expected_changes(self):
        f = self.ids(self.scan())
        for want in ("java.memory", "java.gc", "video.enableVsync", "video.maxFps", "dh.radius", "dh.threads"):
            self.assertIn(want, f)
        for no in ("video.renderDistance", "video.renderClouds"):
            self.assertNotIn(no, f)

    def test_test_builds_are_not_ticked(self):
        self.publish("sodium", jar("sodium"), kind="beta")
        self.assertFalse(self.ids(self.scan())["install.sodium"]["on"])

    def test_offline_still_scans(self):
        with mock.patch.object(o, "modrinth", side_effect=urllib.error.URLError("x")):
            r = self.scan()
        self.assertIn("Modrinth", r["netError"])
        self.assertIn("video.enableVsync", self.ids(r))

    def test_a_replaced_jar_is_read_again(self):
        self.assertEqual(self.scan()["mods"][0]["version"], "1.0")
        (self.game / "mods/dh.jar").write_bytes(jar("distanthorizons", "2.0.1"))
        self.assertEqual(self.scan()["mods"][0]["version"], "2.0.1")

    def test_damaged_and_double_jars(self):
        (self.game / "mods/bad.jar").write_bytes(b"not a zip")
        (self.game / "mods/dh2.jar").write_bytes(jar("distanthorizons", "2"))
        f = self.ids(self.scan())
        self.assertIn("mods.broken.bad.jar", f)
        self.assertIn("mods.twice.distanthorizons", f)

    def test_folder_that_is_not_minecraft(self):
        for bad in (self.dir, "relative", self.dir / "nope"):
            with self.assertRaises(o.UserError):
                o.open_instance(bad)
        self.assertEqual(o.open_instance(self.game / "mods")["root"], self.root)


class ApplyUndo(Base):
    def test_apply_then_undo_restores_every_byte(self):
        self.publish("sodium", jar("sodium"))
        before = self.tree()
        r = self.scan()
        done = o.apply(r, {f["id"] for f in r["findings"]}, lambda t: None)
        self.assertEqual((done["mods"], done["notes"]), (1, []))
        self.assertTrue((self.game / "mods/sodium.jar").is_file())
        cfg = o.read_text(self.root / "instance.cfg")
        self.assertIn("MaxMemAlloc=4096\n", cfg)
        self.assertIn('JvmArgs="-XX:+UseZGC', cfg)
        self.assertFalse([f for f in self.scan()["findings"] if f["kind"] != "note"])  # a second scan is clean
        o.undo(r["instance"])
        self.assertEqual(self.tree(), before)
        with self.assertRaises(o.UserError):
            o.undo(r["instance"])

    def test_c2me_and_distant_horizons_are_lowered_together(self):
        (self.game / "mods/c2me.jar").write_bytes(jar("c2me"))
        self.write(self.game / "config/c2me.toml", 'version = 3\nglobalExecutorParallelism = "default"\n')
        r = self.scan()
        o.apply(r, {"dh.threads"}, lambda t: None)
        self.assertIn("globalExecutorParallelism = 6\n", o.read_text(self.game / "config/c2me.toml"))
        self.assertIn("\t\tnumberOfThreads = 6\n", o.read_text(self.game / "config/DistantHorizons.toml"))
        self.assertNotIn("dh.threads", self.ids(self.scan()))

    def test_chunky_is_switched_off_and_back_on(self):
        (self.game / "mods/Chunky.jar").write_bytes(jar("chunky"))
        self.assertNotIn("mods.chunky", self.ids(self.scan()))  # only the three together cause it
        (self.game / "mods/c2me.jar").write_bytes(jar("c2me"))
        before = self.tree()
        r = self.scan()
        o.apply(r, {"mods.chunky"}, lambda t: None)
        self.assertTrue((self.game / "mods/Chunky.jar.disabled").is_file())
        self.assertNotIn("mods.chunky", self.ids(self.scan()))
        o.undo(r["instance"])
        self.assertEqual(self.tree(), before)

    def test_shader_profile_makes_a_file_and_undo_removes_it(self):
        (self.game / "mods/iris.jar").write_bytes(jar("iris"))
        self.write(self.game / "config/iris.properties", "enableShaders=false\nshaderPack=Pack_1.zip\n")
        (self.game / "shaderpacks").mkdir()
        with zipfile.ZipFile(self.game / "shaderpacks/Pack_1.zip", "w") as z:
            z.writestr("shaders/shaders.properties", "profile.LOW=A=1\r\n  profile.MEDIUM  = SHADOW=2 dist=128.0\r\n")
            z.writestr("shaders/lib/common.glsl", "  #define SHADOW 2 //[1 2 3]\n const float dist = 192.0; //[128.0 192.0]\n")
        before = self.tree()
        r = self.scan()
        o.apply(r, {"iris.profile"}, lambda t: None)
        self.assertEqual(o.read_text(self.game / "shaderpacks/Pack_1.zip.txt"), "SHADOW=2\ndist=128.0\n")
        self.assertNotIn("iris.profile", self.ids(self.scan()))
        # Iris rewrites the file with a date and without values that equal the pack's own
        self.write(self.game / "shaderpacks/Pack_1.zip.txt", "#Sat Dec 26\r\ndist=128.0\r\n")
        self.assertNotIn("iris.profile", self.ids(self.scan()))
        self.assertEqual(o.undo(r["instance"])["notes"], [])
        self.assertEqual(self.tree(), before)

    def test_undo_keeps_what_you_changed_yourself(self):
        r = self.scan()
        o.apply(r, {"video.enableVsync", "video.maxFps"}, lambda t: None)
        f = self.game / "options.txt"
        o.write_text(f, o.read_text(f).replace("maxFps:260", "maxFps:120").replace("space", "x"))
        self.assertEqual(len(o.undo(r["instance"])["notes"]), 1)
        text = o.read_text(f)
        self.assertIn("maxFps:120", text)
        self.assertIn("enableVsync:true", text)
        self.assertIn("key.keyboard.x", text)

    def test_nothing_changes_while_the_game_is_open(self):
        r, before, self.busy = self.scan(), self.tree(), ["Minecraft"]
        with self.assertRaises(o.UserError):
            o.apply(r, {"video.enableVsync"}, lambda t: None)
        self.assertEqual(self.tree(), before)

    def test_required_mods_come_along(self):
        self.publish("lithium", jar("lithium", depends=dict(helper="*")), deps=["helper"])
        self.publish("helper", jar("helper"))
        done = o.apply(self.scan(), {"install.lithium"}, lambda t: None)
        self.assertEqual(done["notes"], [])
        self.assertTrue((self.game / "mods/helper.jar").is_file())

    def test_clashing_mods_are_refused(self):
        (self.game / "mods/old.jar").write_bytes(jar("old", breaks=dict(sodium="*")))
        self.publish("sodium", jar("sodium"))
        self.publish("lithium", jar("lithium", breaks=dict(old="<2")))
        self.publish("krypton", jar("krypton", depends=dict(minecraft=">=27")))
        done = o.apply(self.scan(), {"install.sodium", "install.lithium", "install.krypton"}, lambda t: None)
        self.assertEqual((done["mods"], len(done["notes"])), (0, 3))
        self.assertEqual({p.name for p in (self.game / "mods").iterdir()}, {"dh.jar", "old.jar"})


class Programs(unittest.TestCase):
    def test_sees_the_game_only_for_its_own_instance(self):
        with tempfile.TemporaryDirectory() as d:
            for name in ("javaw.exe", "prismlauncher.exe"):  # harmless stand-ins: Windows' own ping under another name
                shutil.copy(Path(os.environ["SystemRoot"]) / "System32/PING.EXE", Path(d) / name)
            inst = dict(kind="prism", root=Path(d) / "inst \u00e9")
            other = dict(kind="plain", root=Path(d) / "other")
            arg = str(inst["root"]).replace("\\", "/") + "/natives"
            running = [subprocess.Popen([str(Path(d) / n), "-n", "30", "-w", "1", "127.0.0.1", *extra], stdout=subprocess.DEVNULL)
                       for n, extra in (("prismlauncher.exe", []),)]
            # ping refuses unknown arguments, so the path goes in as the program's own name
            running.append(subprocess.Popen(f'"{arg}" -n 30 127.0.0.1', executable=str(Path(d) / "javaw.exe"), stdout=subprocess.DEVNULL))
            try:
                time.sleep(0.5)
                self.assertEqual(o.running(inst), ["Minecraft", "Prism Launcher"])
                self.assertEqual(o.running(other), [])
            finally:
                for p in running:
                    p.kill()
                    p.wait()


class Download(unittest.TestCase):
    def test_bad_downloads_are_refused(self):
        data = jar("x")
        good = modrinth_version("x", data)

        def broken(**k):
            v = json.loads(json.dumps(good))
            v["files"][0].update(k)
            return v
        with mock.patch("urllib.request.urlopen", side_effect=lambda *a, **k: io.BytesIO(data)) as web:
            shared = {}
            with concurrent.futures.ThreadPoolExecutor(4) as pool:  # four mods asking for the same library
                self.assertEqual(list(pool.map(lambda _: o.download(good, shared), range(4))), [("x.jar", data)] * 4)
            self.assertEqual(web.call_count, 1)
            for v in (broken(url="https://evil.example/x.jar"), broken(filename="..\\x.jar"), broken(filename="../../x.jar"), broken(filename="x.exe"), broken(hashes=dict(sha512="0"))):
                with self.assertRaises(o.UserError):
                    o.download(v, {})


class Certificates(unittest.TestCase):
    def test_a_missing_certificate_is_fetched_by_windows_then_retried(self):
        bad, good = urllib.error.URLError(ssl.SSLCertVerificationError("x")), io.BytesIO(b"ok")
        req = urllib.request.Request("https://api.modrinth.com/v2/")
        with mock.patch("urllib.request.urlopen", side_effect=[bad, good]), mock.patch.object(o, "powershell") as ps:
            self.assertEqual(o.fetch(req, 1).read(), b"ok")
            self.assertIn("https://api.modrinth.com/", ps.call_args[0][0])
        with mock.patch("urllib.request.urlopen", side_effect=[bad, bad]), mock.patch.object(o, "powershell"):
            with self.assertRaises(urllib.error.URLError):  # never falls back to an unchecked connection
                o.fetch(req, 1)


class Web(Base):
    def setUp(self):
        super().setUp()
        self.server = app.serve(0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def post(self, path, body, **headers):
        port = self.server.server_address[1]
        req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", json.dumps(body).encode(), {"X-Token": app.TOKEN, **headers})
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.load(e)

    def test_scan_apply_undo_over_http(self):
        with mock.patch.object(o, "read_pc", lambda: PC):
            code, j = self.post("/api/scan", dict(path=str(self.root)))
            self.assertEqual(code, 200)
            path = j["ok"]["path"]
            self.assertEqual(self.post("/api/apply", dict(path=path, ids=["video.enableVsync"]))[1]["ok"]["settings"], 1)
            self.assertEqual(self.post("/api/undo", dict(path=path))[1]["ok"]["settings"], 1)

    def test_two_copies_never_share_a_port(self):
        port = self.server.server_address[1]
        second = app.serve(port)
        self.addCleanup(second.server_close)
        self.assertNotEqual(second.server_address[1], port)
        with mock.patch.object(app, "PORT", port):
            self.assertTrue(app.already_open())
        with mock.patch.object(app, "PORT", 1):
            self.assertFalse(app.already_open())

    def test_edge_is_not_told_to_restart_itself(self):
        # with this variable Edge starts a second process and ends the first, which looks like a closed window
        with mock.patch.dict(os.environ, {"__COMPAT_LAYER": "DetectorsAppHealth"}), mock.patch.object(app, "browser", lambda: "msedge.exe"), \
                mock.patch("subprocess.run") as run:
            app.show("http://127.0.0.1:1/")
        self.assertNotIn("__COMPAT_LAYER", run.call_args[1]["env"])
        self.assertIn("PATH", run.call_args[1]["env"])

    def test_firefox_is_used_when_it_is_the_default(self):
        with mock.patch("winreg.OpenKey"), mock.patch("winreg.QueryValue", return_value=__file__):
            with mock.patch("winreg.QueryValueEx", return_value=("FirefoxURL-308046B0AF4A39CB", 1)):
                self.assertIsNone(app.browser())
            with mock.patch("winreg.QueryValueEx", return_value=("MSEdgeHTM", 1)):
                self.assertEqual(app.browser(), __file__)

    def test_a_tab_in_use_keeps_the_program_running(self):
        naps = []

        def nap(_):
            naps.append(1)
            if len(naps) == 100:
                app.Handler.seen += 1  # the page called
        with mock.patch.object(app, "browser", lambda: None), mock.patch("webbrowser.open"), mock.patch("time.sleep", nap), \
                mock.patch.object(app.Handler, "seen", 0):  # an old time, as after the PC was asleep
            app.show("http://127.0.0.1:1/")
        self.assertEqual(len(naps), 280)  # 15 minutes counted again from the call

    def test_other_websites_are_refused(self):
        self.assertEqual(self.post("/api/instances", {}, **{"X-Token": "wrong"})[0], 403)
        self.assertEqual(self.post("/api/instances", {}, Host="evil.example")[0], 403)

    def test_bad_requests_get_a_message(self):
        self.assertEqual(self.post("/api/scan", dict(path="C:/nope"))[0], 400)
        self.assertEqual(self.post("/api/apply", dict(path="never scanned", ids=[]))[0], 400)
        self.assertEqual(self.post("/api/scan", [])[0], 500)
        self.assertEqual(self.post("/api/none", {})[0], 404)


if __name__ == "__main__":
    unittest.main()
