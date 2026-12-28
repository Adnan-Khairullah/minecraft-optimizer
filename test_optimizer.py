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


if __name__ == "__main__":
    unittest.main()
