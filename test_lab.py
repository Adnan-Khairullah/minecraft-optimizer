"""Tests for auto-tune, the bad mod finder and the version mover. The game itself is replaced by a stand-in."""
import json
import struct
import time
import unittest
from unittest import mock

import app
import lab
import optimizer as o
from test_optimizer import PC, Base, archive, jar


class Say:
    """A job that only remembers what was said."""

    def __init__(self):
        self.step = self.steps = 0
        self.left, self.log, self.scan, self.said = None, [], None, []

    def say(self, text, step=None):
        self.said.append(text)
        self.step = step or self.step

    def check(self):
        pass


class Lab(Base):
    def setUp(self):
        super().setUp()
        world = self.game / "saves/World"
        world.mkdir(parents=True)
        (world / "level.dat").write_bytes(b"x")
        self.plays = []
        for p in (mock.patch.object(lab, "prism", lambda: "prism.exe"), mock.patch.object(lab.Copy, "play", self.stand_in(self.plays)), mock.patch.object(o, "read_pc", lambda: PC)):
            p.start()
            self.addCleanup(p.stop)
        self.crash, self.report = (lambda on: False), True
        self.speed = lambda copy: 100

    def stand_in(self, plays):
        test = self

        def play(copy, world=False):
            on = {f.name for f in (copy.game / "mods").glob("*.jar")}
            plays.append(on)
            if test.crash(on):
                return dict(ok=False, why="java.lang.RuntimeException: boom\n\tat bad.Thing.go(Thing.java:1)", report=test.report, still=None, fly=None)
            n = test.speed(copy)
            return dict(ok=True, why="", still=(n, n), fly=(n, n))
        return play

    def add(self, name, data):
        (self.game / "mods" / name).write_bytes(data)

    def inst(self):
        return o.open_instance(self.root)


class Tune(Lab):
    def test_keeps_what_helps_and_leaves_the_real_instance_alone(self):
        before = self.tree()

        def speed(copy):
            text = o.read_text(copy.game / "options.txt")
            dh = o.read_text(copy.game / "config/DistantHorizons.toml")
            return 100 + 50 * ("enableVsync:false" in text) + 40 * ("RenderDistanceRadius = 128" in dh) - 30 * ("numberOfThreads = 6" in dh)
        self.speed = speed
        job = Say()
        r = lab.tune(self.inst(), job)
        got = {t["title"]: t for t in r["tried"]}
        self.assertEqual((r["before"]["fly"][0], r["after"]["fly"][0]), (100, 150))
        self.assertTrue(got["Remove the FPS limits"]["helps"])
        self.assertFalse(got["Stop far terrain from hogging the processor"]["helps"])
        far = got["Shorten the far view"]
        self.assertTrue(far["helps"] and far["looks"])  # measured, but it is the user's choice
        self.assertAlmostEqual(far["gain"], 27, delta=1)
        self.assertEqual(self.tree(), before)
        self.assertFalse((self.root.parent / o.TEST_COPY).exists())
        ids = {i for t in r["tried"] if t["helps"] and not t["looks"] for i in t["ids"]}
        o.apply(job.scan, ids, lambda t: None)
        self.assertIn("enableVsync:false", o.read_text(self.game / "options.txt"))

    def test_small_differences_are_noise(self):
        self.speed = lambda copy: 100 + len(self.plays) % 3
        self.assertFalse([t for t in lab.tune(self.inst(), Say())["tried"] if t["helps"]])

    def test_a_change_that_crashes_is_taken_back(self):
        self.publish("sodium", jar("sodium"))
        self.crash = lambda on: "sodium.jar" in on
        r = lab.tune(self.inst(), Say())
        self.assertIsNone(next(t for t in r["tried"] if t["title"] == "Add Sodium")["gain"])
        self.assertNotIn("sodium.jar", self.plays[-1])

    def test_needs_a_world_and_a_closed_launcher(self):
        self.busy = ["Prism Launcher"]
        with self.assertRaisesRegex(o.UserError, "Close Prism Launcher"):
            lab.tune(self.inst(), Say())
        self.busy = []
        (self.game / "saves/World/level.dat").unlink()
        with self.assertRaisesRegex(o.UserError, "needs a singleplayer world"):
            lab.tune(self.inst(), Say())

    def test_stop_deletes_the_copy(self):
        job = Say()
        job.say = mock.Mock(side_effect=[None, None, lab.Stopped])
        with self.assertRaises(lab.Stopped):
            lab.tune(self.inst(), job)
        self.assertFalse((self.root.parent / o.TEST_COPY).exists())

    def test_a_copy_that_fails_halfway_is_deleted(self):
        with mock.patch.object(lab, "set_option", side_effect=OSError("disk full")), self.assertRaises(OSError):
            lab.Copy(self.inst(), Say())
        self.assertFalse((self.root.parent / o.TEST_COPY).exists())

    def test_a_copy_that_could_not_be_deleted_is_found_next_time(self):
        copy = lab.Copy(self.inst(), Say())
        with open(copy.game / "options.txt"), mock.patch.object(time, "sleep"):  # an open file can't be deleted
            lab.delete_copy(copy.root)
            self.assertTrue((copy.root / lab.MARK).is_file())
        lab.delete_copy(copy.root)
        self.assertFalse(copy.root.exists())

    def test_stop_while_downloading_leaves_nothing(self):
        for n in ("sodium", "lithium", "ferrite-core", "entityculling", "immediatelyfast", "moreculling", "ixeris", "krypton"):
            self.publish(n, jar(n))
        real = o.download
        job = Say()

        def say(text, step=None):
            if text.startswith("Downloading"):
                raise lab.Stopped
        job.say = say
        with mock.patch.object(o, "download", lambda *a: (time.sleep(0.05), real(*a))[1]), self.assertRaises(lab.Stopped):
            lab.tune(self.inst(), job)
        time.sleep(0.4)
        self.assertFalse((self.root.parent / o.TEST_COPY).exists())

    def test_a_failed_download_is_not_called_a_crash(self):
        self.publish("sodium", jar("sodium"))
        with mock.patch.object(o, "download", side_effect=o.UserError("damaged")):
            r = lab.tune(self.inst(), Say())
        self.assertNotIn("Add Sodium", [t["title"] for t in r["tried"]])

    def test_the_copy_is_judged_by_the_same_logs(self):
        for i in ("chunky", "c2me"):
            self.add(i + ".jar", jar(i))
        (self.game / "logs").mkdir()
        self.write(self.game / "logs/latest.log", "all fine\n")  # no complaint about Chunky, so no advice about it
        self.assertNotIn("Switch Chunky off until you need it", [t["title"] for t in lab.tune(self.inst(), Say())["tried"]])

    def test_only_its_own_copy_is_deleted(self):
        theirs = self.root.parent / o.TEST_COPY
        theirs.mkdir()
        (theirs / "mine.txt").write_text("keep")
        with self.assertRaisesRegex(o.UserError, "in the way"):
            lab.Copy(self.inst(), Say())
        self.assertTrue((theirs / "mine.txt").exists())


class Frames(Lab):
    def test_average_and_slowest_frames(self):
        with lab.Copy(self.inst(), Say()) as copy:
            frames = [10_000] * 990 + [100_000] * 10  # 100 FPS, with ten slow frames
            (copy.game / "frames.bin").write_bytes(struct.pack(">q", 1_000_000) + struct.pack(f">{len(frames)}i", *frames))
            self.assertEqual(copy.fps(0, 2000), (91.7, 10.0))
            self.assertEqual(copy.fps(1000, 1005), (100.0, 100.0))
            with self.assertRaises(o.UserError):
                copy.fps(3000, 3001)

    def test_the_flight_pack_is_only_in_the_copy(self):
        with lab.Copy(self.inst(), Say()) as copy:
            copy.add_world(self.game / "saves/World")
            pack = copy.game / "saves/test/datapacks/mcopt"
            self.assertTrue((pack / "data/mcopt/function/tick.mcfunction").is_file() and (pack / "data/minecraft/tags/functions/load.json").is_file())
            self.assertFalse((self.game / "saves/World/datapacks").exists())


class Launch(Lab):
    def start(self, *ends):
        """Start through a stand-in for Prism. `ends`: exit codes of the short-lived second process, None if it stays open."""
        made = []

        def popen(cmd, **k):
            p = mock.Mock(cmd=cmd, pid=1)
            p.poll.return_value = None
            if "--launch" in cmd:
                end = ends[sum("--launch" in m.cmd for m in made)]
                p.wait.side_effect = [end] if end is not None else lab.subprocess.TimeoutExpired("prism", 10)
            made.append(p)
            return p
        with mock.patch.object(lab.subprocess, "Popen", popen), mock.patch.object(time, "sleep"):
            copy = lab.Copy(self.inst(), Say())
            self.addCleanup(lab.delete_copy, copy.root)
            copy.launch(True)
        return copy, made, popen

    def test_prism_stays_open_until_java_settings_change(self):
        copy, made, popen = self.start(0, 0, 0)
        with mock.patch.object(lab.subprocess, "Popen", popen), mock.patch.object(lab.subprocess, "run"), mock.patch.object(time, "sleep"):
            copy.launch(True)
            self.assertEqual(sum("--launch" not in p.cmd for p in made), 1)
            copy.config(JvmArgs='"-Xss2m"')
            copy.launch(True)
            self.assertEqual(sum("--launch" not in p.cmd for p in made), 2)

    def test_asks_again_and_keeps_track_of_the_open_prism(self):
        copy, made, _ = self.start(1, 1, 0)
        self.assertEqual(len(made), 4)
        self.assertIs(copy.launcher, made[0])
        lab.delete_copy(copy.root)
        copy, made, _ = self.start(None)
        self.assertIs(copy.launcher, made[1])
        lab.delete_copy(copy.root)
        with self.assertRaisesRegex(o.UserError, "didn't answer"):
            self.start(1, 1, 1, 1)


class FindBad(Lab):
    def setUp(self):
        super().setUp()
        for n in range(40):
            self.add(f"m{n:02}.jar", jar(f"m{n:02}"))

    def test_one_bad_mod(self):
        self.crash = lambda on: "m17.jar" in on
        job = Say()
        r = lab.find_bad(self.inst(), job)
        self.assertEqual([f["id"] for f in r["found"]], ["bad.m17.jar"])
        self.assertLess(len(self.plays), 11)
        o.apply(job.scan, {"bad.m17.jar"}, lambda t: None)
        self.assertTrue((self.game / "mods/m17.jar.disabled").exists())
        o.undo(self.inst())
        self.assertTrue((self.game / "mods/m17.jar").exists())

    def test_the_crash_report_gives_a_shortcut(self):
        self.add("bad.jar", archive({"fabric.mod.json": '{"id": "bad", "version": "1"}', "bad/Thing.class": ""}))
        self.crash = lambda on: "bad.jar" in on
        self.assertEqual(lab.find_bad(self.inst(), Say())["names"], ["bad"])
        self.assertEqual(len(self.plays), 2)

    def test_the_reason_comes_from_a_crash_report_only(self):
        self.crash = lambda on: "m17.jar" in on
        self.assertIn("boom", lab.find_bad(self.inst(), Say())["reason"])
        self.report = False
        self.assertEqual(lab.find_bad(self.inst(), Say())["reason"], "")

    def test_a_misused_library_is_not_blamed(self):
        self.add("lib.jar", archive({"fabric.mod.json": '{"id": "lib", "version": "1"}', "bad/Thing.class": ""}))
        self.add("user.jar", jar("user", depends=dict(lib="*")))
        self.crash = lambda on: "user.jar" in on
        self.assertEqual(lab.find_bad(self.inst(), Say())["names"], ["User"])

    def test_mods_that_need_fabric_api_are_never_tried_without_it(self):
        self.add("api.jar", jar("fabric-api", provides=["fabric"]))
        self.add("needs.jar", jar("needs", depends=dict(fabric="*")))
        self.crash = lambda on: "m17.jar" in on or "needs.jar" in on and "api.jar" not in on
        self.assertEqual(lab.find_bad(self.inst(), Say())["names"], ["M17"])

    def test_two_that_clash(self):
        self.crash = lambda on: {"m03.jar", "m31.jar"} <= on
        r = lab.find_bad(self.inst(), Say())
        self.assertEqual(sorted(r["names"]), ["M03", "M31"])
        self.assertEqual(sum(f["on"] for f in r["found"]), 1)

    def test_users_of_a_bad_library_go_off_with_it(self):
        self.add("lib.jar", jar("lib"))
        self.add("user.jar", jar("user", depends=dict(lib="*")))
        self.crash = lambda on: "lib.jar" in on
        r = lab.find_bad(self.inst(), Say())
        self.assertEqual({f["id"] for f in r["found"] if f["on"]}, {"bad.lib.jar", "bad.user.jar"})
        self.assertFalse([on for on in self.plays if "user.jar" in on and "lib.jar" not in on])

    def test_no_crash_and_not_a_mod(self):
        self.assertIn("started fine", lab.find_bad(self.inst(), Say())["text"])
        self.crash = lambda on: True
        self.assertIn("without any mods", lab.find_bad(self.inst(), Say())["text"])

    def test_what_fabric_says_is_passed_on(self):
        text = "[main/ERROR]: Incompatible mods found!\nnet.fabricmc.loader.impl.FormattedException: Some of your mods are incompatible with the game or each other!\nA potential solution has been determined, this may resolve your problem:\n\t - Install fabric-api, any version.\nMore details:\n\t - Mod 'A' (a) 1 requires any version of fabric-api, which is missing!\n\tat x.y.z(A.java:1)"
        self.assertEqual(lab.loader_says(text)[0], "Install fabric-api, any version.")
        self.assertEqual(lab.loader_says("fine"), [])


class Jobs(Lab):
    def test_one_at_a_time_and_stop(self):
        def slow(inst, job):
            while True:
                job.check()
                time.sleep(0.01)
        with mock.patch.object(lab, "tune", slow), mock.patch.object(app, "job", None):
            app.ROUTES["/api/tune"](dict(path=str(self.root)))
            self.assertTrue(app.job.view()["running"])
            app.stop({})
            app.job.thread.join(5)
            v = app.job.view()
            self.assertFalse(v["running"])
            self.assertIn("Stopped", v["error"])
            json.dumps(v)
            with self.assertRaises(o.UserError):
                app.lab_apply(dict(ids=[]))


if __name__ == "__main__":
    unittest.main()
