"""Tests for EDU Mode parental controls (xshelld + xproxy).

Run from the repo root:  python3 -m unittest discover -s tests -v
No root, GTK or network needed: everything is redirected to a temp directory.
"""
import http.client
import importlib.machinery
import importlib.util
import json
import os
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace

BIN = os.path.join(os.path.dirname(__file__), "..", "live-build", "config", "includes.chroot", "usr", "local", "bin")
TMP = tempfile.mkdtemp(prefix="edudb8os-test-")
ENV = {
    "XSHELL_UPDATE_ROOT": os.path.join(TMP, "root"),
    "XSHELL_EDUCFG": os.path.join(TMP, "edu.json"),
    "XSHELL_ACC": os.path.join(TMP, "account.json"),
    "XSHELL_USAGE": os.path.join(TMP, "usage.json"),
    "XSHELL_PROXYLOG": os.path.join(TMP, "proxy.log"),
    "XSHELL_NO_APPLY": "1",
    "XSHELL_NO_CHPASSWD": "1",
    "XSHELL_PORT": "18081",
    "XSHELL_PREFS": os.path.join(TMP, "prefs.json"),
    "XSHELL_IMGDIRS": os.path.join(TMP, "pics") + os.pathsep + os.path.join(TMP, "pics2"),
    "XSHELL_LIMITPIN": os.path.join(TMP, "limitpin.json"),
    "XSHELL_NOTIFY": os.path.join(TMP, "notify.json"),
    "XSHELL_REMIND": os.path.join(TMP, "reminders.json"),
    "XSHELL_FOCUS": os.path.join(TMP, "focus.json"),
    "XSHELL_DRY": "1",                      # the API tests must never really power the machine off
    "XSHELL_TODOS": os.path.join(TMP, "todos.json"),
    "XSHELL_DEBDIRS": os.path.join(TMP, "dl"),
    "XSHELL_APPLIMITS": os.path.join(TMP, "applimits.json"),
    "XSHELL_APPUSE": os.path.join(TMP, "appusage.json"),
    "XPROXY_CONF": os.path.join(TMP, "none.conf"),
    "XPROXY_MODE_FILE": os.path.join(TMP, "mode"),
    "XPROXY_EXTRA": os.path.join(TMP, "root", "etc", "xfceproxy", "extra-allow"),
    "XPROXY_EXTRA_BLOCK": os.path.join(TMP, "root", "etc", "xfceproxy", "extra-block"),
}
os.environ.update(ENV)


def load(name):
    path = os.path.abspath(os.path.join(BIN, name))
    loader = importlib.machinery.SourceFileLoader(name, path)
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


xd = load("xshelld")
wb = load("xshell-winbar")
xp = load("xproxy")
xd.time.sleep = lambda *_: None          # no 1 second penalty in tests


def hm(h, m=0):
    return SimpleNamespace(tm_hour=h, tm_min=m)


def reset():
    for f in (ENV["XSHELL_EDUCFG"], ENV["XSHELL_USAGE"], ENV["XSHELL_PROXYLOG"], ENV["XSHELL_APPLIMITS"], ENV["XSHELL_APPUSE"], ENV["XSHELL_NOTIFY"], ENV["XSHELL_REMIND"], ENV["XSHELL_FOCUS"], ENV["XSHELL_LIMITPIN"], ENV["XSHELL_PREFS"]):
        if os.path.exists(f):
            os.remove(f)
    xd._fail.update(n=0, until=0.0)
    xd._pinfail.update(n=0, until=0.0)


class Bedtime(unittest.TestCase):
    def test_disabled_always_open(self):
        self.assertTrue(xd.in_hours({}, hm(3)))

    def test_daytime_window(self):
        cfg = {"hours": {"enabled": True, "start": "07:00", "end": "20:00"}}
        self.assertTrue(xd.in_hours(cfg, hm(7, 0)))
        self.assertTrue(xd.in_hours(cfg, hm(19, 59)))
        self.assertFalse(xd.in_hours(cfg, hm(20, 0)))
        self.assertFalse(xd.in_hours(cfg, hm(6, 59)))

    def test_window_crossing_midnight(self):
        cfg = {"hours": {"enabled": True, "start": "14:00", "end": "02:00"}}
        self.assertTrue(xd.in_hours(cfg, hm(23)))
        self.assertTrue(xd.in_hours(cfg, hm(1, 30)))
        self.assertFalse(xd.in_hours(cfg, hm(8)))

    def test_garbage_times_fall_back_to_defaults(self):
        h = xd.hours_cfg({"hours": {"enabled": True, "start": "99:99", "end": "x"}})
        self.assertEqual((h["start"], h["end"]), ("07:00", "20:00"))


class Limits(unittest.TestCase):
    def setUp(self):
        reset()

    def test_weekday_weekend_and_legacy(self):
        self.assertEqual(xd.base_limit({}, False), 45)
        self.assertEqual(xd.base_limit({"limit": 60}, True), 60)
        cfg = {"limit_weekday": 30, "limit_weekend": 90}
        self.assertEqual((xd.base_limit(cfg, False), xd.base_limit(cfg, True)), (30, 90))

    def test_limits_are_clamped(self):
        self.assertTrue(xd.parent_action("limits", {"weekday": 9999, "weekend": -5}))
        cfg = xd.jload(ENV["XSHELL_EDUCFG"], {})
        self.assertEqual((cfg["limit_weekday"], cfg["limit_weekend"]), (300, 0))
        self.assertFalse(xd.parent_action("limits", "nope"))

    def test_bonus_adds_up_caps_and_clears(self):
        xd.parent_action("bonus", 15)
        xd.parent_action("bonus", 30)
        cfg = xd.jload(ENV["XSHELL_EDUCFG"], {})
        self.assertEqual(xd.bonus_today(cfg), 45)
        for _ in range(5):
            xd.parent_action("bonus", 120)
        self.assertEqual(xd.bonus_today(xd.jload(ENV["XSHELL_EDUCFG"], {})), 240)
        xd.parent_action("bonus", 0)
        self.assertEqual(xd.bonus_today(xd.jload(ENV["XSHELL_EDUCFG"], {})), 0)

    def test_old_bonus_does_not_count(self):
        cfg = {"bonus": {"date": "2000-01-01", "min": 90}}
        self.assertEqual(xd.bonus_today(cfg), 0)

    def test_hours_validation(self):
        self.assertFalse(xd.parent_action("hours", {"enabled": True, "start": "25:00", "end": "20:00"}))
        self.assertTrue(xd.parent_action("hours", {"enabled": True, "apps": True, "start": "08:30", "end": "19:45"}))
        self.assertEqual(xd.hours_cfg(xd.jload(ENV["XSHELL_EDUCFG"], {}))["end"], "19:45")


class Websites(unittest.TestCase):
    def setUp(self):
        reset()

    def listfile(self, name):
        with open(os.path.join(TMP, "root", "etc", "xfceproxy", name)) as f:
            return f.read().split()

    def test_allow_and_block_write_proxy_files(self):
        self.assertTrue(xd.parent_action("add", "WWW.Example.com"))
        self.assertTrue(xd.parent_action("block", "bad.example.org"))
        self.assertEqual(self.listfile("extra-allow"), ["example.com"])
        self.assertEqual(self.listfile("extra-block"), ["bad.example.org"])
        self.assertTrue(xd.parent_action("unblock", "bad.example.org"))
        self.assertEqual(self.listfile("extra-block"), [])

    def test_bad_hostnames_rejected(self):
        for bad in ("", "localhost", "a b.com", "http://x.com", "x.com/path", "-x.com", "x;rm -rf /.com"):
            self.assertFalse(xd.parent_action("block", bad), bad)

    def test_unknown_action_rejected(self):
        self.assertFalse(xd.parent_action("format-disk", "x"))


class Apps(unittest.TestCase):
    def setUp(self):
        reset()
        self.d = os.path.join(TMP, "applications")
        os.makedirs(self.d, exist_ok=True)
        for n, name in (("game.desktop", "Fun Game"), ("chat.desktop", "Chat")):
            with open(os.path.join(self.d, n), "w") as f:
                f.write(f"[Desktop Entry]\nType=Application\nName={name}\nExec={n[:-8]}\n")
        xd.save_acc({"name": "kid", "mode": "edu", "salt": "00" * 16, "hash": "x"})
        self.orig = xd.glob.glob
        xd.glob.glob = lambda pat: [os.path.join(self.d, f) for f in sorted(os.listdir(self.d))] if "/usr/share/applications" in pat else []

    def tearDown(self):
        xd.glob.glob = self.orig

    def test_hidden_apps_leave_child_list_but_stay_for_parent(self):
        self.assertEqual({a["id"] for a in xd.apps()}, {"game.desktop", "chat.desktop"})
        self.assertTrue(xd.parent_action("hide", "chat.desktop"))
        self.assertEqual({a["id"] for a in xd.apps()}, {"game.desktop"})
        parent = {a["id"]: a["hidden"] for a in xd.apps(parent=True)}
        self.assertEqual(parent, {"game.desktop": False, "chat.desktop": True})
        self.assertTrue(xd.parent_action("show", "chat.desktop"))
        self.assertEqual(len(xd.apps()), 2)

    def test_bad_desktop_id_rejected(self):
        self.assertFalse(xd.parent_action("hide", "../../etc/passwd"))
        self.assertFalse(xd.parent_action("hide", "x.desktop; rm"))

    def test_installs_toggle(self):
        self.assertTrue(xd.installs_allowed())
        xd.parent_action("installs", False)
        self.assertFalse(xd.installs_allowed())


class Lockout(unittest.TestCase):
    def setUp(self):
        reset()
        salt = "ab" * 16
        xd.save_acc({"name": "p", "mode": "edu", "salt": salt, "hash": xd.hash_pw("right-pass", salt)})

    def test_five_wrong_tries_lock_even_the_right_password(self):
        for _ in range(4):
            self.assertEqual(xd.check_pw("wrong"), (False, False))
        self.assertEqual(xd.check_pw("wrong"), (False, True))
        self.assertEqual(xd.check_pw("right-pass"), (False, True))
        xd._fail["until"] = time.time() - 1          # five minutes pass
        self.assertEqual(xd.check_pw("right-pass"), (True, False))

    def test_success_resets_counter(self):
        for _ in range(3):
            xd.check_pw("wrong")
        self.assertTrue(xd.check_pw("right-pass")[0])
        self.assertEqual(xd._fail["n"], 0)


class Activity(unittest.TestCase):
    def test_summary_counts_hosts_not_paths(self):
        reset()
        d = time.strftime("%Y-%m-%d")
        lines = [f"{d} 10:00:00 127.0.0.1 CONNECT www.khanacademy.org:443",
                 f"{d} 10:00:05 127.0.0.1 CONNECT www.khanacademy.org:443",
                 f"{d} 10:01:00 127.0.0.1 GET example.com/secret/page?q=1",
                 f"{d} 10:02:00 127.0.0.1 BLOCK games.example:443",
                 f"{d} 10:02:01 127.0.0.1 APP home /",
                 f"{d} 10:02:02 127.0.0.1 ERROR OSError()",
                 f"2001-01-01 10:00:00 127.0.0.1 CONNECT old.example:443"]
        with open(ENV["XSHELL_PROXYLOG"], "w") as f:
            f.write("\n".join(lines) + "\n")
        r = xd.activity_summary()
        self.assertTrue(r["available"])
        self.assertEqual(r["visited"][0], {"host": "www.khanacademy.org", "n": 2})
        self.assertIn({"host": "example.com", "n": 1}, r["visited"])
        self.assertEqual(r["blocked"], [{"host": "games.example", "n": 1}])
        self.assertNotIn("secret", json.dumps(r))
        self.assertNotIn("old.example", json.dumps(r))

    def test_missing_log(self):
        reset()
        self.assertFalse(xd.activity_summary()["available"])


class Proxy(unittest.TestCase):
    def setUp(self):
        reset()
        xp.EDU_ALLOW = ["wikipedia.org", "*.wikipedia.org", "khanacademy.org", "*.khanacademy.org"]
        os.makedirs(os.path.dirname(ENV["XPROXY_EXTRA"]), exist_ok=True)
        for f in (ENV["XPROXY_EXTRA"], ENV["XPROXY_EXTRA_BLOCK"]):
            open(f, "w").close()
        with open(ENV["XPROXY_MODE_FILE"], "w") as f:
            f.write("edu\n")

    def test_edu_allows_list_and_blocks_rest(self):
        self.assertFalse(xp.edu_blocked("en.wikipedia.org"))
        self.assertTrue(xp.edu_blocked("youtube.com"))

    def test_parent_allow(self):
        with open(ENV["XPROXY_EXTRA"], "w") as f:
            f.write("example.com\n")
        self.assertFalse(xp.edu_blocked("www.example.com"))

    def test_parent_block_beats_allow_and_covers_subdomains(self):
        with open(ENV["XPROXY_EXTRA_BLOCK"], "w") as f:
            f.write("wikipedia.org\n")
        self.assertTrue(xp.edu_blocked("en.wikipedia.org"))
        self.assertTrue(xp.edu_blocked("wikipedia.org"))
        self.assertFalse(xp.edu_blocked("khanacademy.org"))

    def test_work_mode_ignores_everything(self):
        with open(ENV["XPROXY_MODE_FILE"], "w") as f:
            f.write("work\n")
        with open(ENV["XPROXY_EXTRA_BLOCK"], "w") as f:
            f.write("wikipedia.org\n")
        self.assertFalse(xp.edu_blocked("youtube.com"))
        self.assertFalse(xp.edu_blocked("wikipedia.org"))

    def test_log_rotates(self):
        xp.LOG = os.path.join(TMP, "rot.log")
        xp.LOG_MAX = 100
        open(xp.LOG, "w").write("x" * 500)
        xp.log("hello")
        self.assertTrue(os.path.exists(xp.LOG + ".1"))
        self.assertIn("hello", open(xp.LOG).read())


class AppLimits(unittest.TestCase):
    def setUp(self):
        reset()
        self.d = os.path.join(TMP, "applications2")
        os.makedirs(self.d, exist_ok=True)
        for n, name, extra in (("foot.desktop", "Terminal", "Exec=foot\n"), ("game.desktop", "Fun Game", "Exec=/usr/bin/fungame %U\nStartupWMClass=FunGame\n")):
            with open(os.path.join(self.d, n), "w") as f:
                f.write(f"[Desktop Entry]\nType=Application\nName={name}\n{extra}")
        self.orig = xd.glob.glob
        xd.glob.glob = lambda pat: [os.path.join(self.d, f) for f in sorted(os.listdir(self.d))] if "/usr/share/applications" in pat else []
        xd._didx = (0.0, {})
        xd.save_acc({"name": "u", "mode": "work", "salt": "00" * 16, "hash": "x"})

    def tearDown(self):
        xd.glob.glob = self.orig
        xd._didx = (0.0, {})

    def win(self, app, focused=True):
        return {"app": app, "pid": 1, "focused": focused}

    def test_index_candidates(self):
        idx = xd.desktop_index()
        self.assertEqual(idx["game.desktop"]["cands"], {"game", "fungame"})
        self.assertIn("foot", idx["foot.desktop"]["cands"])

    def test_set_remove_validate(self):
        self.assertTrue(xd.applimit_action("work", "set", {"id": "foot.desktop", "min": 20}))
        self.assertEqual(xd.app_limits("work"), {"foot.desktop": 20})
        self.assertEqual(xd.app_limits("edu"), {})                     # limits are per mode
        for bad in ({"id": "nope.desktop", "min": 5}, {"id": "../x.desktop", "min": 5}, {"id": "foot.desktop", "min": "x"}, "foot.desktop"):
            self.assertFalse(xd.applimit_action("work", "set", bad), bad)
        self.assertTrue(xd.applimit_action("work", "remove", "foot.desktop"))
        self.assertEqual(xd.app_limits("work"), {})

    def test_only_focused_time_counts_and_app_is_closed_at_limit(self):
        idx, lim, u = xd.desktop_index(), {"game.desktop": 1}, {"date": "x", "sec": {}}
        doomed, changed = xd.enforce_app_limits(lim, [self.win("FunGame", False)], 10, idx, u)
        self.assertEqual((doomed, changed, u["sec"]), ([], False, {}))   # open but not in use: no time used
        for _ in range(5):
            doomed, _ = xd.enforce_app_limits(lim, [self.win("FunGame")], 10, idx, u)
        self.assertEqual(u["sec"]["game.desktop"], 50)
        self.assertEqual(doomed, [])
        doomed, _ = xd.enforce_app_limits(lim, [self.win("FunGame"), self.win("foot", False)], 10, idx, u)
        self.assertEqual([w["app"] for w in doomed], ["FunGame"])         # only that app, not others

    def test_zero_minutes_blocks_all_day(self):
        doomed, _ = xd.enforce_app_limits({"foot.desktop": 0}, [self.win("foot", False)], 5, xd.desktop_index(), {"date": "x", "sec": {}})
        self.assertEqual(len(doomed), 1)

    def test_usage_resets_on_new_day(self):
        xd.jsave(ENV["XSHELL_APPUSE"], {"date": "2000-01-01", "sec": {"foot.desktop": 999}})
        self.assertEqual(xd.app_usage()["sec"], {})

    def test_state_lists_choices_without_limited_apps(self):
        xd.applimit_action("work", "set", {"id": "foot.desktop", "min": 10})
        st = xd.applimits_state("work")
        self.assertEqual([x["id"] for x in st["limits"]], ["foot.desktop"])
        self.assertNotIn("foot.desktop", [c["id"] for c in st["choices"]])


class DebInstall(unittest.TestCase):
    def setUp(self):
        self.dl = ENV["XSHELL_DEBDIRS"]
        os.makedirs(self.dl, exist_ok=True)

    def build(self, name, arch="all", pkg="hello-test"):
        import subprocess
        root = os.path.join(TMP, "pkgroot-" + name)
        os.makedirs(os.path.join(root, "DEBIAN"), exist_ok=True)
        with open(os.path.join(root, "DEBIAN", "control"), "w") as f:
            f.write(f"Package: {pkg}\nVersion: 1.2\nArchitecture: {arch}\nMaintainer: t <t@example.com>\nDescription: A test package\n more detail\n")
        out = os.path.join(self.dl, name)
        subprocess.run(["dpkg-deb", "--build", root, out], check=True, capture_output=True)
        return out

    def test_list_and_info(self):
        p = self.build("good.deb")
        open(os.path.join(self.dl, "notes.txt"), "w").close()
        names = [x["name"] for x in xd.list_debs()]
        self.assertIn("good.deb", names)
        self.assertNotIn("notes.txt", names)
        i = xd.deb_info(p)
        self.assertTrue(i["ok"] and i["arch_ok"])
        self.assertEqual((i["package"], i["version"], i["desc"]), ("hello-test", "1.2", "A test package"))

    def test_wrong_architecture_is_flagged(self):
        native = xd.deb_info(self.build("native.deb"))["native"]
        other = "arm64" if native != "arm64" else "amd64"
        i = xd.deb_info(self.build("other.deb", arch=other))
        self.assertTrue(i["ok"])
        self.assertFalse(i["arch_ok"])

    def test_invalid_file_is_rejected(self):
        bad = os.path.join(self.dl, "broken.deb")
        with open(bad, "w") as f:
            f.write("not a deb")
        self.assertFalse(xd.deb_info(bad)["ok"])

    def test_only_listed_files_can_be_installed(self):
        p = self.build("ok.deb")
        self.assertEqual(xd.safe_deb(p), os.path.realpath(p))
        for bad in ("/etc/passwd", "/var/cache/apt/archives/x.deb", "", None, 5, self.dl + "/../" + os.path.basename(TMP) + "/nothing.deb"):
            self.assertIsNone(xd.safe_deb(bad), bad)

    def test_symlinks_are_not_listed_or_followed(self):
        p = self.build("real.deb")
        link = os.path.join(self.dl, "link.deb")
        if os.path.lexists(link):
            os.remove(link)
        os.symlink(p, link)
        self.assertNotIn("link.deb", [x["name"] for x in xd.list_debs()])
        outside = os.path.join(TMP, "outside.deb")
        open(outside, "w").close()
        evil = os.path.join(self.dl, "evil.deb")
        if os.path.lexists(evil):
            os.remove(evil)
        os.symlink(outside, evil)
        self.assertIsNone(xd.safe_deb(evil))


class Productivity(unittest.TestCase):
    def test_calculator_basics(self):
        for expr, want in (("2+2", "4"), ("(12 + 8) * 3", "60"), ("2^10", "1024"), ("sqrt(81)", "9"), ("10/4", "2.5"),
                           ("7 // 2", "3"), ("-3 + +5", "2"), ("round(2.567, 1)", "2.6"), ("max(3, 9, 4)", "9"), ("pi * 2", "6.28318530718"),
                           ("6 × 7", "42"), ("9 ÷ 3", "3")):
            self.assertEqual(xd.safe_calc(expr), want, expr)

    def test_calculator_refuses_code_and_junk(self):
        for bad in ("__import__('os').system('id')", "open('/etc/passwd')", "().__class__", "[1,2]", "'a'*5", "x+1", "lambda: 1",
                    "2 ** 99999999", "9**9**9**9", "1/0", "sqrt(-1)", "", "   ", "1 +", "a" * 300, "True + 1", "1e999 * 1e999",
                    "abs(1, key=2)", "print(1)", "2 if 1 else 3", "(1).real"):
            self.assertIsNone(xd.safe_calc(bad), bad)

    def test_todos_are_cleaned(self):
        raw = [{"text": "  Buy milk  ", "done": 1}, {"text": "", "done": False}, {"text": 5}, "x", {"text": "y" * 500}] + [{"text": "t"}] * 300
        out = xd.clean_todos(raw)
        self.assertEqual(out[0], {"text": "Buy milk", "done": True})
        self.assertEqual(len(out[1]["text"]), 200)
        self.assertEqual(len(out), 200)
        self.assertEqual(xd.clean_todos("nope"), [])

    def test_catalog_is_sane(self):
        names = [n for apps_ in xd.WORK_CATALOG.values() for n, _ in apps_]
        self.assertEqual(len(names), len(set(names)))                  # no package listed twice
        for n in names:
            self.assertTrue(xd.PKG.match(n), n)
        self.assertEqual(xd.catalog_names(), set(names))

    def test_catalog_marks_installed_and_follows_mode(self):
        reset()
        work = xd.catalog(False, {"vlc"})
        flat = {a["name"]: a["installed"] for c in work for a in c["apps"]}
        self.assertTrue(flat["vlc"])
        self.assertFalse(flat["gimp"])
        edu = xd.catalog(True, set())
        self.assertEqual([c["name"] for c in edu], ["Learning and creativity"])
        self.assertEqual({a["name"] for a in edu[0]["apps"]}, set(xd.EDU_PKGS))
        xd.parent_action("installs", False)                              # parent turned installs off: nothing to browse
        self.assertEqual(xd.catalog(True, set()), [])

    def test_installed_pkgs_reads_dpkg(self):
        got = xd.installed_pkgs(["bash", "definitely-not-a-package-zz"])
        self.assertIn("bash", got)
        self.assertNotIn("definitely-not-a-package-zz", got)


class SoftwareStore(unittest.TestCase):
    ROOT = os.path.join(os.path.dirname(__file__), "..", "live-build", "config")

    def setUp(self):
        reset()
        self.d = os.path.join(TMP, "applications3")
        os.makedirs(self.d, exist_ok=True)
        for n, name in (("org.gnome.Software.desktop", "Software"), ("org.kde.discover.desktop", "Discover"), ("fun.desktop", "Fun")):
            with open(os.path.join(self.d, n), "w") as f:      # deliberately no 'System' category, so only the explicit block can hide them
                f.write(f"[Desktop Entry]\nType=Application\nName={name}\nExec=x\nCategories=GNOME;GTK;\n")
        self.orig = xd.glob.glob
        xd.glob.glob = lambda pat: [os.path.join(self.d, f) for f in sorted(os.listdir(self.d))] if "/usr/share/applications" in pat else []

    def tearDown(self):
        xd.glob.glob = self.orig

    def test_store_apps_hidden_in_edu_but_shown_in_work(self):
        xd.save_acc({"name": "k", "mode": "edu", "salt": "00" * 16, "hash": "x"})
        self.assertEqual([a["id"] for a in xd.apps()], ["fun.desktop"])
        self.assertEqual([a["id"] for a in xd.apps(parent=True)], ["fun.desktop"])    # not even listed as an option for the parent to un-hide
        xd.save_acc({"name": "k", "mode": "work", "salt": "00" * 16, "hash": "x"})
        self.assertEqual(len(xd.apps()), 3)

    def test_software_command_is_known_and_updater_may_ship_the_polkit_rule(self):
        self.assertEqual(xd.CMDS["software"], ["gnome-software"])
        self.assertEqual(xd.target("etc/polkit-1/rules.d/49-xshell-store.rules"), ("/etc/polkit-1/rules.d/49-xshell-store.rules", 0o644))
        self.assertIsNone(xd.target("etc/polkit-1/rules.d/00-evil.rules"))

    def test_polkit_rule_only_allows_work_mode(self):
        rule = open(os.path.join(self.ROOT, "includes.chroot/etc/polkit-1/rules.d/49-xshell-store.rules")).read()
        self.assertIn('"/etc/xfceproxy/mode"', rule)
        self.assertIn('=== "work"', rule)
        self.assertIn("polkit.Result.YES", rule)
        self.assertIn("polkit.Result.NO", rule)                  # everything else, including EDU and an unreadable mode file, is refused
        self.assertEqual(rule.count("{"), rule.count("}"))
        self.assertEqual(rule.count("("), rule.count(")"))

    def test_iso_installs_the_store(self):
        pk = open(os.path.join(self.ROOT, "package-lists/store.list.chroot")).read().split()
        for need in ("gnome-software", "gnome-software-plugin-flatpak", "flatpak", "packagekit"):
            self.assertIn(need, pk)
        self.assertIn("gnome-software", xd.catalog_names())
        self.assertIn("plasma-discover", xd.catalog_names())


class AppSearch(unittest.TestCase):
    """filter_entries lives in xshell-ui, which needs GTK; pull just that function out and test it on its own."""

    @classmethod
    def setUpClass(cls):
        import ast
        src = open(os.path.join(BIN, "xshell-ui")).read()
        fn = next(n for n in ast.parse(src).body if isinstance(n, ast.FunctionDef) and n.name == "filter_entries")
        ns = {}
        exec(compile(ast.Module([fn], []), "filter_entries", "exec"), ns)
        cls.f = staticmethod(ns["filter_entries"])
        cls.apps = [{"name": n} for n in ("Firefox", "Files", "GIMP Image Editor", "Mousepad", "Image Viewer", "Settings", "Task Manager")]

    def names(self, q):
        return [e["name"] for e in self.f(self.apps, q)]

    def test_empty_search_keeps_everything_in_order(self):
        self.assertEqual(self.names(""), [e["name"] for e in self.apps])
        self.assertEqual(self.names("   "), [e["name"] for e in self.apps])

    def test_case_insensitive_substring(self):
        self.assertEqual(self.names("FIRE"), ["Firefox"])
        self.assertEqual(self.names("pad"), ["Mousepad"])

    def test_all_words_must_match_and_prefix_matches_come_first(self):
        self.assertEqual(self.names("image"), ["Image Viewer", "GIMP Image Editor"])
        self.assertEqual(self.names("image edit"), ["GIMP Image Editor"])
        self.assertEqual(self.names("fi"), ["Firefox", "Files"])

    def test_no_match_gives_empty_list(self):
        self.assertEqual(self.names("zzzz"), [])


class Spotlight(unittest.TestCase):
    """Spotlight's ranking lives in xshell-ui (needs GTK), so pull those plain functions out and test them alone."""

    @classmethod
    def setUpClass(cls):
        import ast
        import re
        import urllib.parse
        cls.src = open(os.path.join(BIN, "xshell-ui")).read()
        tree = ast.parse(cls.src)
        want = {"filter_entries", "looks_like_math", "spotlight_results"}
        nodes = [n for n in tree.body if (isinstance(n, ast.FunctionDef) and n.name in want)
                 or (isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "CALC_OK")]
        cls.ns = {"re": re, "urllib": urllib}
        exec(compile(ast.Module(nodes, []), "spotlight", "exec"), cls.ns)
        cls.entries = [{"name": n} for n in ("Firefox", "Files", "GIMP Image Editor", "Calculator", "Settings", "YouTube", "Gmail")]

    def res(self, q, edu=False, calc=None):
        return self.ns["spotlight_results"](self.entries, q, edu, calc or {})

    def test_math_detection(self):
        m = self.ns["looks_like_math"]
        for yes in ("12*8", "(3+4)^2", "sqrt(81)", "100 / 4", "15 % 4", "6 × 7"):
            self.assertTrue(m(yes), yes)
        for no in ("firefox", "2048", "win 11", "gimp 2.8", "", "rm -rf /;", "a+b"):
            self.assertFalse(m(no), no)

    def test_empty_search_shows_nothing(self):
        self.assertEqual(self.res(""), [])
        self.assertEqual(self.res("   "), [])

    def test_apps_then_web_search_in_work_mode(self):
        r = self.res("fire")
        self.assertEqual([x["kind"] for x in r], ["app", "web"])
        self.assertEqual(r[0]["label"], "Firefox")
        self.assertEqual(r[1]["url"], "https://www.google.com/search?q=fire")

    def test_web_query_is_url_encoded(self):
        self.assertTrue(self.res("a&b c")[-1]["url"].endswith("q=a%26b+c"))

    def test_no_web_search_in_edu_mode(self):
        self.assertEqual([x["kind"] for x in self.res("fire", edu=True)], ["app"])
        self.assertEqual(self.res("zzzz", edu=True), [])

    def test_finished_sum_comes_first_and_pending_or_invalid_sums_are_left_out(self):
        r = self.res("12*8", calc={"12*8": "96"})
        self.assertEqual((r[0]["kind"], r[0]["label"], r[0]["result"]), ("calc", "12*8 = 96", "96"))
        self.assertNotIn("calc", [x["kind"] for x in self.res("12*8")])                    # answer not back yet
        self.assertNotIn("calc", [x["kind"] for x in self.res("12*8", calc={"12*8": None})])  # not valid maths

    def test_at_most_six_apps(self):
        many = [{"name": f"App {i}"} for i in range(20)]
        r = self.ns["spotlight_results"](many, "app", True, {})
        self.assertEqual(len(r), 6)

    def test_shortcuts_are_wired_up(self):
        self.assertIn("Gdk.KEY_Control_L", self.src)                    # Spotlight is the Ctrl+Alt chord...
        self.assertIn("Gdk.KEY_Alt_L", self.src)
        self.assertIn('chord and self.page == "desk"', self.src)         # ...taken only on the desktop
        self.assertIn("Ctrl+Alt or Action+Space", self.src)
        # Ctrl+S is Save: it saves the Notes and is never turned into a Spotlight toggle
        keyfn = self.src[self.src.index("    def on_key"):self.src.index("    def on_usr1")]
        self.assertIn("self.save_notes()", keyfn)
        self.assertEqual(keyfn.count("toggle_spot"), 1)                  # the one call is the Ctrl+Alt chord
        self.assertIn("signal.SIGUSR1", self.src)
        bar = open(os.path.join(BIN, "xshell-winbar")).read()
        self.assertIn("Mod4+space", bar)
        self.assertIn("-USR1", bar)
        self.assertNotIn("Control+s", bar.lower())                          # no global Ctrl+S binding that would steal Save
        self.assertIn("signal.SIGUSR2", self.src)                          # global Ctrl+Alt reaches the shell as SIGUSR2
        self.assertIn("-USR2", bar)
        for text in (self.src, bar):                                         # the key is called "Action" for users, never "Super+"
            self.assertNotIn("Super+", text)
        self.assertIn("Action+Space", self.src)
        self.assertIn("Action+F", bar)


class GlobalCtrlAlt(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import ast
        cls.src = open(os.path.join(BIN, "xshell-winbar")).read()
        cls.mod = load("xshell-winbar")

    def test_bindings_cover_both_orders_and_both_keys_and_fire_on_release(self):
        cmds = self.mod.ctrlalt_bindings()
        combos = {c[2] for c in cmds}
        self.assertEqual(combos, {"Control+Alt_L", "Control+Alt_R", "Mod1+Control_L", "Mod1+Control_R"})
        for c in cmds:
            self.assertEqual(c[:2], ("bindsym", "--release"))
            self.assertEqual(c[3], "exec")
            self.assertIn("-USR2", c[4])
            self.assertIn("workspace number 1", c[4])
            self.assertIn("[x]shell-ui", c[4])             # pkill must not match its own shell

    def test_can_be_switched_off(self):
        self.assertEqual(self.mod.ctrlalt_bindings(opted_out=True), [])
        self.assertTrue(self.mod.OPT_OUT.endswith("/.config/xshell/no-global-ctrlalt"))

    def test_main_applies_them_unless_opted_out(self):
        self.assertIn("ctrlalt_bindings(os.path.exists(OPT_OUT))", self.src)

    def test_shell_ignores_the_signal_when_it_already_handled_the_key(self):
        ui = open(os.path.join(BIN, "xshell-ui")).read()
        fn = ui[ui.index("    def on_usr2"):ui.index("    def toggle_spot")]
        self.assertIn("not self.is_active()", fn)          # on the desktop the GTK handler already toggled; no double toggle


class Notifications(unittest.TestCase):
    def setUp(self):
        reset()

    def test_sequence_and_since(self):
        self.assertEqual(xd.notifications_since(None), {"seq": 0, "items": []})
        xd.notify("one")
        xd.notify("two")
        self.assertEqual([i["text"] for i in xd.notifications_since(0)["items"]], ["one", "two"])
        self.assertEqual([i["text"] for i in xd.notifications_since(1)["items"]], ["two"])
        self.assertEqual(xd.notifications_since(2)["items"], [])
        self.assertEqual(xd.notifications_since(None), {"seq": 2, "items": []})     # a fresh shell never replays old messages

    def test_keeps_only_the_last_20_and_trims_text(self):
        for i in range(30):
            xd.notify("x" * 500 if i == 29 else f"m{i}")
        got = xd.notifications_since(0)
        self.assertEqual(got["seq"], 30)
        self.assertEqual(len(got["items"]), 20)
        self.assertEqual(len(got["items"][-1]["text"]), 200)

    def test_garbage_since_is_harmless(self):
        xd.notify("a")
        self.assertEqual(len(xd.notifications_since("junk")["items"]), 1)


class Reminders(unittest.TestCase):
    def setUp(self):
        reset()

    def test_in_minutes_fires_once_then_stays_listed_as_done(self):
        now = 1_000_000.0
        rid = xd.add_reminder("Call mum", minutes=10, now=now)
        self.assertEqual(rid, 1)
        self.assertEqual(xd.due_reminders(now + 599), [])
        self.assertEqual(xd.due_reminders(now + 601), ["Call mum"])
        self.assertEqual(xd.due_reminders(now + 700), [])                              # never twice
        self.assertEqual(xd.notifications_since(0)["items"][0]["text"], "⏰ Call mum")
        self.assertTrue(xd.clean_reminders(xd.jload(ENV["XSHELL_REMIND"], {})["items"])[0]["done"])
        xd.due_reminders(now + 700 + 86400)                                            # dropped a day later
        self.assertEqual(xd.jload(ENV["XSHELL_REMIND"], {})["items"], [])

    def test_at_clock_time_today_or_tomorrow(self):
        base = time.mktime((2030, 5, 5, 10, 0, 0, 0, 0, -1))
        a = xd.add_reminder("later", hhmm="15:30", now=base)
        b = xd.add_reminder("tomorrow", hhmm="09:00", now=base)
        items = {i["id"]: i["at"] for i in xd.clean_reminders(xd.jload(ENV["XSHELL_REMIND"], {})["items"])}
        self.assertEqual(items[a], time.mktime((2030, 5, 5, 15, 30, 0, 0, 0, -1)))
        self.assertEqual(items[b], time.mktime((2030, 5, 6, 9, 0, 0, 0, 0, -1)))

    def test_invalid_input_is_refused(self):
        for kw in ({"minutes": "x"}, {"minutes": None, "hhmm": "25:61"}, {"hhmm": "7pm"}, {}):
            self.assertIsNone(xd.add_reminder("x", **kw), kw)
        now = 1_000_000.0                                    # out-of-range minutes are clamped into 1..1440, like the time limits
        for given, want in ((0, 60), (99999, 1440 * 60)):
            rid = xd.add_reminder("clamp", minutes=given, now=now)
            at = {i["id"]: i["at"] for i in xd.clean_reminders(xd.jload(ENV["XSHELL_REMIND"], {})["items"])}[rid]
            self.assertEqual(at - now, want)
        self.assertIsNone(xd.add_reminder("   ", minutes=5))
        self.assertIsNone(xd.add_reminder(None, minutes=5))

    def test_delete_and_ids_increase(self):
        a, b = xd.add_reminder("a", minutes=5), xd.add_reminder("b", minutes=6)
        xd.delete_reminder(a)
        self.assertEqual([i["text"] for i in xd.clean_reminders(xd.jload(ENV["XSHELL_REMIND"], {})["items"])], ["b"])
        self.assertEqual(xd.add_reminder("c", minutes=7), b + 1)


class Focus(unittest.TestCase):
    def setUp(self):
        reset()
        self.d = os.path.join(TMP, "applications4")
        os.makedirs(self.d, exist_ok=True)
        with open(os.path.join(self.d, "game.desktop"), "w") as f:
            f.write("[Desktop Entry]\nType=Application\nName=Fun Game\nExec=fungame\n")
        self.orig = xd.glob.glob
        xd.glob.glob = lambda pat: [os.path.join(self.d, f) for f in sorted(os.listdir(self.d))] if "/usr/share/applications" in pat else []
        xd._didx = (0.0, {})
        xd.save_acc({"name": "u", "mode": "work", "salt": "00" * 16, "hash": "x"})

    def tearDown(self):
        xd.glob.glob = self.orig
        xd._didx = (0.0, {})

    def test_full_cycle_work_break_idle_counts_the_session(self):
        t = 5_000_000.0
        self.assertTrue(xd.focus_action("start", {"work": 25, "brk": 5}, now=t))
        self.assertEqual(xd.focus_state()["phase"], "work")
        xd.focus_tick(t + 100)
        self.assertEqual(xd.focus_state()["phase"], "work")                            # not finished yet
        xd.focus_tick(t + 25 * 60 + 1)
        st = xd.focus_state()
        self.assertEqual((st["phase"], st["sessions"]), ("break", 1))
        xd.focus_tick(t + 25 * 60 + 5 * 60 + 5)
        self.assertEqual(xd.focus_state()["phase"], "idle")
        texts = [i["text"] for i in xd.notifications_since(0)["items"]]
        self.assertTrue(texts[0].startswith("🍅 Focus session done"))
        self.assertTrue(texts[1].startswith("Break over"))

    def test_no_break_goes_straight_to_idle_and_stop_works(self):
        t = 6_000_000.0
        xd.focus_action("start", {"work": 1, "brk": 0}, now=t)
        xd.focus_tick(t + 61)
        self.assertEqual((xd.focus_state()["phase"], xd.focus_state()["sessions"]), ("idle", 1))
        xd.focus_action("start", {"work": 30}, now=t)
        xd.focus_action("stop", None)
        self.assertEqual(xd.focus_state()["phase"], "idle")

    def test_values_are_clamped_and_bad_actions_refused(self):
        xd.focus_action("start", {"work": 99999, "brk": -3}, now=1.0)
        st = xd.focus_state()
        self.assertEqual((st["work"], st["brk"]), (120, 0))
        self.assertFalse(xd.focus_action("explode", None))

    def test_distracting_apps_only_paused_during_a_work_session(self):
        t = time.time()
        self.assertTrue(xd.focus_action("block_add", "game.desktop"))
        self.assertFalse(xd.focus_action("block_add", "nope.desktop"))
        self.assertFalse(xd.focus_action("block_add", "../x.desktop"))
        self.assertEqual(xd.focus_blocklist(), [])                                      # idle: nothing paused
        xd.focus_action("start", {"work": 25, "brk": 5}, now=t)
        self.assertEqual(xd.focus_blocklist(), ["game.desktop"])
        xd.focus_action("stop", None)
        self.assertEqual(xd.focus_blocklist(), [])
        xd.focus_action("block_remove", "game.desktop")
        self.assertEqual(xd.focus_state()["block"], [])

    def test_view_has_names_and_choices(self):
        xd.focus_action("block_add", "game.desktop")
        v = xd.focus_view()
        self.assertEqual(v["blocked"], [{"id": "game.desktop", "name": "Fun Game"}])
        self.assertNotIn("game.desktop", [c["id"] for c in v["choices"]])


class LimitWarnings(unittest.TestCase):
    def test_one_warning_per_app_at_five_minutes(self):
        idx = {"a.desktop": {"name": "App A", "cands": {"a"}}}
        u = {"date": "x", "sec": {"a.desktop": 25 * 60}}                  # 30 min limit, 5 min left
        w = xd.limit_warnings({"a.desktop": 30}, u, idx)
        self.assertEqual(w, ["App A: about 5 minutes left today"])
        self.assertEqual(xd.limit_warnings({"a.desktop": 30}, u, idx), [])           # not repeated
        self.assertEqual(xd.limit_warnings({"a.desktop": 30}, {"sec": {"a.desktop": 10 * 60}}, idx), [])   # too early
        self.assertEqual(xd.limit_warnings({"a.desktop": 30}, {"sec": {"a.desktop": 30 * 60}}, idx), [])   # already used up
        self.assertEqual(xd.limit_warnings({"a.desktop": 5}, {"sec": {"a.desktop": 60}}, idx), [])           # tiny limits are not nagged


class SpotlightQuickActions(Spotlight):
    """todo / remind shortcuts typed into Spotlight (inherits the same GTK-free function loader)."""

    def kinds(self, q, edu=False):
        return [x["kind"] for x in self.res(q, edu=edu)]

    def test_todo_shortcut(self):
        r = self.res("todo buy milk")
        self.assertEqual((r[0]["kind"], r[0]["text"], r[0]["label"]), ("todo", "buy milk", "Add to To-Do: buy milk"))
        self.assertEqual(self.kinds("TODO   call dad", edu=True)[0], "todo")           # works in Kids Mode too
        self.assertNotIn("todo", self.kinds("todo"))                                    # nothing to add yet
        self.assertNotIn("todo", self.kinds("todolist app"))

    def test_remind_shortcut_forms(self):
        for q, n, text in (("remind 10 call mum", 10, "call mum"), ("remind me in 5 min drink water", 5, "drink water"),
                           ("Remind me 30 minutes check oven", 30, "check oven"), ("remind in 2 m stretch", 2, "stretch")):
            r = self.res(q)[0]
            self.assertEqual((r["kind"], r["minutes"], r["text"]), ("remind", n, text), q)
        self.assertIn("min: call mum", self.res("remind 10 call mum")[0]["label"])

    def test_remind_rejects_nonsense(self):
        for q in ("remind 0 x", "remind 99999 x", "remind me later", "remind 10", "reminder 10 x"):
            self.assertNotIn("remind", self.kinds(q), q)

    def test_shortcuts_come_before_apps_and_web(self):
        self.assertEqual(self.kinds("todo fire")[0], "todo")


class ToastReader(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.f = staticmethod(load("xshell-winbar").new_notifications)

    def test_first_read_only_reports_position(self):
        self.assertEqual(self.f({"seq": 7, "items": [{"id": 7, "text": "x"}]}, None), ([], 7))

    def test_only_newer_messages(self):
        data = {"seq": 3, "items": [{"id": 1, "text": "a"}, {"id": 2, "text": "b"}, {"id": 3, "text": "c"}]}
        self.assertEqual(self.f(data, 1), (["b", "c"], 3))
        self.assertEqual(self.f(data, 3), ([], 3))

    def test_missing_or_broken_file_is_harmless(self):
        for bad in ({}, None, "x", {"seq": "no"}, {"seq": 2, "items": "no"}, {"seq": 2, "items": [{"id": "x", "text": 1}, 5]}):
            self.assertEqual(self.f(bad, 0)[0], [], bad)


class BootSplash(unittest.TestCase):
    ROOT = os.path.join(os.path.dirname(__file__), "..", "live-build", "config")
    THEME = os.path.join(ROOT, "includes.chroot", "usr", "share", "plymouth", "themes", "db8")

    def read(self, *p):
        with open(os.path.join(*p)) as f:
            return f.read()

    def test_theme_files_and_images(self):
        from PIL import Image
        for n in ("db8.plymouth", "db8.script", "logo.png", "bar_track.png", "bar_fill.png"):
            self.assertTrue(os.path.isfile(os.path.join(self.THEME, n)), n)
        self.assertEqual(Image.open(os.path.join(self.THEME, "logo.png")).size, (616, 300))
        t, f = Image.open(os.path.join(self.THEME, "bar_track.png")), Image.open(os.path.join(self.THEME, "bar_fill.png"))
        self.assertEqual(t.mode, "RGBA")
        self.assertEqual(f.mode, "RGBA")
        self.assertLess(f.size[1], t.size[1])                 # the fill sits inside the track

    def test_theme_descriptor(self):
        import configparser
        c = configparser.ConfigParser()
        c.read(os.path.join(self.THEME, "db8.plymouth"))
        self.assertEqual(c["Plymouth Theme"]["ModuleName"], "script")
        self.assertTrue(c["script"]["ScriptFile"].endswith("/themes/db8/db8.script"))
        self.assertTrue(c["script"]["ImageDir"].endswith("/themes/db8"))

    def test_script_shows_logo_bar_and_finishes_at_100_percent(self):
        sc = self.read(self.THEME, "db8.script")
        self.assertEqual(sc.count("{"), sc.count("}"))
        self.assertEqual(sc.count("("), sc.count(")"))
        self.assertIn('Image("logo.png")', sc)
        self.assertIn('Image("bar_track.png")', sc)
        self.assertIn('Image("bar_fill.png")', sc)
        self.assertIn("Window.SetBackgroundTopColor(1.0, 0.0, 0.0)", sc)         # the logo's own red
        for hook in ("SetRefreshFunction", "SetBootProgressFunction", "SetQuitFunction"):
            self.assertIn("Plymouth." + hook, sc)
        quit_body = sc[sc.index("fun quit_cb"):sc.index("Plymouth.SetQuitFunction")]
        self.assertIn("set_bar(1)", quit_body)

    def test_logo_is_the_uploaded_one(self):
        import hashlib
        up = "/mnt/user-data/uploads/DB8_Logo_Final.png"
        if os.path.exists(up):
            h = lambda p: hashlib.sha256(open(p, "rb").read()).hexdigest()
            self.assertEqual(h(up), h(os.path.join(self.THEME, "logo.png")))

    def test_build_wiring(self):
        self.assertIn("plymouth", self.read(self.ROOT, "package-lists", "bootsplash.list.chroot").split())
        conf = self.read(self.ROOT, "includes.chroot", "etc", "plymouth", "plymouthd.conf")
        self.assertIn("Theme=db8", conf)
        hook = os.path.join(self.ROOT, "hooks", "normal", "0200-db8-bootsplash.hook.chroot")
        self.assertTrue(os.access(hook, os.X_OK))
        txt = self.read(hook)
        self.assertIn("plymouth-set-default-theme db8", txt)
        self.assertIn("update-initramfs -u", txt)
        self.assertTrue(txt.rstrip().endswith("exit 0"))                           # a splash problem must never fail the ISO build
        boot = self.read(self.ROOT, "..", "auto", "config")
        self.assertIn("quiet splash", boot)


class MoreTime(unittest.TestCase):
    def setUp(self):
        reset()
        self.d = os.path.join(TMP, "applications5")
        os.makedirs(self.d, exist_ok=True)
        with open(os.path.join(self.d, "game.desktop"), "w") as f:
            f.write("[Desktop Entry]\nType=Application\nName=Fun Game\nExec=fungame\n")
        self.orig = xd.glob.glob
        xd.glob.glob = lambda pat: [os.path.join(self.d, f) for f in sorted(os.listdir(self.d))] if "/usr/share/applications" in pat else []
        xd._didx = (0.0, {})
        xd.save_acc({"name": "k", "mode": "edu", "salt": "00" * 16, "hash": "x"})
        xd.applimit_action("edu", "set", {"id": "game.desktop", "min": 30})

    def tearDown(self):
        xd.glob.glob = self.orig
        xd._didx = (0.0, {})

    def test_pin_must_be_exactly_six_digits_and_is_stored_hashed(self):
        for bad in ("12345", "1234567", "12345a", "", " 123456", None, 123456, "１２３４５６"):
            self.assertFalse(xd.set_limit_pin(bad), bad)
        self.assertFalse(xd.pin_is_set())
        self.assertTrue(xd.set_limit_pin("482915"))
        self.assertTrue(xd.pin_is_set())
        self.assertNotIn("482915", open(ENV["XSHELL_LIMITPIN"]).read())                  # never stored in the clear

    def test_checking_the_pin(self):
        self.assertEqual(xd.check_pin("111111"), (False, False))                           # none set yet
        xd.set_limit_pin("482915")
        self.assertEqual(xd.check_pin("482915"), (True, False))
        self.assertEqual(xd.check_pin("482916"), (False, False))
        self.assertEqual(xd.check_pin("48291"), (False, False))
        self.assertEqual(xd.check_pin(None), (False, False))
        self.assertEqual(xd.check_pin("４８２９１５"), (False, False))                          # full-width digits never match

    def test_five_wrong_pins_lock_even_the_right_one(self):
        xd.set_limit_pin("482915")
        for _ in range(4):
            self.assertEqual(xd.check_pin("000000"), (False, False))
        self.assertEqual(xd.check_pin("000000"), (False, True))
        self.assertEqual(xd.check_pin("482915"), (False, True))
        xd._pinfail["until"] = time.time() - 1
        self.assertEqual(xd.check_pin("482915"), (True, False))

    def test_pin_lockout_is_separate_from_the_password_lockout(self):
        xd.set_limit_pin("482915")
        xd._fail["until"] = time.time() + 300
        self.assertEqual(xd.check_pin("482915"), (True, False))

    def test_targets_list_firefox_only_in_edu_and_all_app_limits(self):
        edu = {t["id"]: t for t in xd.more_time_targets("edu")}
        self.assertEqual(set(edu), {"firefox", "game.desktop"})
        self.assertEqual(edu["game.desktop"]["limit"], 30)
        self.assertEqual(xd.more_time_targets("work"), [])                                  # no work limits set

    def test_grant_extends_an_app_limit_for_today_only(self):
        self.assertTrue(xd.grant_more_time("edu", "game.desktop", 15))
        u = xd.app_usage()
        self.assertEqual(xd.app_extra(u, "game.desktop"), 15)
        self.assertEqual({t["id"]: t["limit"] for t in xd.more_time_targets("edu")}["game.desktop"], 45)
        xd.jsave(ENV["XSHELL_APPUSE"], {"date": "2000-01-01", "sec": {}, "extra": {"game.desktop": 99}})
        self.assertEqual(xd.app_extra(xd.app_usage(), "game.desktop"), 0)                   # a new day starts again from the plain limit

    def test_extra_time_lets_the_app_run_again(self):
        idx, u = xd.desktop_index(), {"date": "x", "sec": {"game.desktop": 30 * 60}}
        win = [{"app": "game", "pid": 1, "focused": True}]
        self.assertEqual(len(xd.enforce_app_limits({"game.desktop": 30}, win, 10, idx, u)[0]), 1)     # used up: closed
        u["extra"] = {"game.desktop": 15}
        self.assertEqual(xd.enforce_app_limits({"game.desktop": 30}, win, 10, idx, u)[0], [])         # extended: allowed
        self.assertEqual(u["sec"]["game.desktop"], 30 * 60 + 10)

    def test_enforce_reports_which_apps_were_closed(self):
        idx, u, hit = xd.desktop_index(), {"date": "x", "sec": {"game.desktop": 30 * 60}}, []
        xd.enforce_app_limits({"game.desktop": 30}, [{"app": "game", "pid": 1, "focused": False}], 5, idx, u, hit)
        self.assertEqual(hit, ["game.desktop"])
        hit.clear()
        xd.enforce_app_limits({"game.desktop": 30}, [], 5, idx, u, hit)                      # nothing running, nothing closed
        self.assertEqual(hit, [])

    def test_granting_clears_the_warning_flags_so_they_can_come_again(self):
        xd.jsave(ENV["XSHELL_APPUSE"], {"date": time.strftime("%Y-%m-%d"), "sec": {}, "warned": ["game.desktop"], "expired": ["game.desktop"]})
        xd.grant_more_time("edu", "game.desktop", 10)
        u = xd.app_usage()
        self.assertEqual((u["warned"], u["expired"]), ([], []))

    def test_warnings_use_the_extended_limit(self):
        idx = {"a.desktop": {"name": "A", "cands": {"a"}}}
        u = {"sec": {"a.desktop": 25 * 60}, "extra": {"a.desktop": 30}}                      # 60 min allowed now, 35 left
        self.assertEqual(xd.limit_warnings({"a.desktop": 30}, u, idx), [])

    def test_firefox_grant_adds_to_the_bonus_and_resets_the_toast_flag(self):
        xd.save_usage({"date": time.strftime("%Y-%m-%d"), "sec": 99999, "told": True})
        before = xd.edu_limit()
        self.assertTrue(xd.grant_more_time("edu", "firefox", 30))
        self.assertEqual(xd.edu_limit(), before + 30)
        self.assertNotIn("told", xd.usage())
        self.assertFalse(xd.grant_more_time("work", "firefox", 30))                          # the Firefox limit exists only in EDU Mode

    def test_grant_limits_and_refusals(self):
        self.assertTrue(xd.grant_more_time("edu", "game.desktop", 4))                       # too small: clamped up to the 5 minute minimum
        self.assertEqual(xd.app_extra(xd.app_usage(), "game.desktop"), 5)
        for bad in (("edu", "nope.desktop", 15), ("edu", "../x.desktop", 15), ("edu", "", 15), ("edu", None, 15), ("edu", "game.desktop", "x")):
            self.assertFalse(xd.grant_more_time(*bad), bad)

    def test_daily_cap_is_240_extra_minutes(self):
        for _ in range(5):
            xd.grant_more_time("edu", "game.desktop", 120)
        self.assertEqual(xd.app_extra(xd.app_usage(), "game.desktop"), 240)

    def test_each_grant_raises_a_toast(self):
        xd.grant_more_time("edu", "game.desktop", 15)
        self.assertIn("Added 15 minutes to Fun Game", xd.notifications_since(0)["items"][-1]["text"])

    def test_launch_gate_counts_extra_time(self):
        xd.jsave(ENV["XSHELL_APPUSE"], {"date": time.strftime("%Y-%m-%d"), "sec": {"game.desktop": 30 * 60}})
        self.assertTrue(xd.app_time_up("edu", "game.desktop"))
        xd.grant_more_time("edu", "game.desktop", 10)
        self.assertFalse(xd.app_time_up("edu", "game.desktop"))

    def test_pin_can_be_set_through_the_parent_and_limits_actions(self):
        self.assertTrue(xd.parent_action("applimit_pin", "135790"))
        self.assertTrue(xd.pin_is_set())
        self.assertTrue(xd.applimits_state("edu")["pin_set"])
        self.assertFalse(xd.parent_action("applimit_pin", "12"))
        self.assertTrue(xd.applimit_action("work", "pin", "246802"))
        self.assertEqual(xd.check_pin("246802"), (True, False))


class MoreTimeUi(unittest.TestCase):
    """GTK is not available in the tests, so check the wiring in the source."""

    @classmethod
    def setUpClass(cls):
        cls.src = open(os.path.join(BIN, "xshell-ui")).read()

    def test_button_panel_and_pin_entry(self):
        self.assertIn('btn("⏱ More time"', self.src)
        self.assertIn('self.open_panel("moretime")', self.src)
        self.assertIn('self.pst.add_named(b, "moretime")', self.src)
        self.assertIn("def on_moretime", self.src)                       # open_panel calls on_<panel name>
        self.assertIn("self.build_more()", self.src)
        self.assertIn("set_max_length(6)", self.src)
        self.assertIn("digits_only", self.src)
        self.assertIn('"/api/moretime"', self.src)

    def test_button_is_shown_on_the_desktop_in_both_modes(self):
        self.assertIn("self.morebtn.set_visible(desk)", self.src)
        self.assertIn('self.morebtn.set_visible(self.page == "desk")', self.src)

    def test_pin_setup_is_in_the_app_limits_tab_for_both_modes(self):
        tab = self.src[self.src.index("    def ptab_limits"):self.src.index("    def work_call")]
        self.assertIn('call("applimit_pin"', tab)
        self.assertIn("Limit PIN", tab)
        self.assertIn("work_call", self.src)

    def test_refused_launch_messages_point_to_the_button(self):
        dm = open(os.path.join(BIN, "xshelld")).read()
        self.assertEqual(dm.count("Tap More time to ask for extra."), 2)           # Firefox and per-app limits
        self.assertIn("Tap ⏱ More time on the desktop", dm)                          # the toasts


class Appearance(unittest.TestCase):
    def setUp(self):
        reset()
        self.pics = os.path.join(TMP, "pics")
        os.makedirs(self.pics, exist_ok=True)
        for f in os.listdir(self.pics):
            p = os.path.join(self.pics, f)
            os.remove(p)

    def put(self, name, size=100, age=0):
        p = os.path.join(self.pics, name)
        with open(p, "wb") as f:
            f.write(b"x" * size)
        if age:
            os.utime(p, (time.time() - age, time.time() - age))
        return p

    def test_only_real_images_are_listed_newest_first(self):
        self.put("old.png", age=500)
        self.put("new.JPG", age=10)
        self.put("notes.txt")
        self.put("empty.png", size=0)
        os.symlink("/etc/passwd", os.path.join(self.pics, "link.png"))
        names = [x["name"] for x in xd.list_images()]
        self.assertEqual(names, ["new.JPG", "old.png"])

    def test_huge_files_are_skipped_and_list_is_capped(self):
        big = self.put("big.png", size=1)
        os.truncate(big, 41 * 2**20)
        for i in range(50):
            self.put(f"p{i}.png")
        got = xd.list_images()
        self.assertNotIn("big.png", [x["name"] for x in got])
        self.assertEqual(len(got), 40)

    def test_missing_folders_are_fine(self):
        self.assertEqual(xd.list_images(), [])

    def test_prefs_accept_only_valid_values(self):
        self.assertTrue(xd.set_prefs({"wallpaper": 5}))
        self.assertTrue(xd.set_prefs({"theme": "light"}))
        self.assertTrue(xd.set_prefs({"wallpaper_custom": True, "wallpaper_file": "wallpaper-1700000000.jpg"}))
        pr = xd.jload(ENV["XSHELL_PREFS"], {})
        self.assertEqual((pr["wallpaper"], pr["theme"], pr["wallpaper_custom"], pr["wallpaper_file"]), (5, "light", True, "wallpaper-1700000000.jpg"))
        for bad in ({"wallpaper": 6}, {"wallpaper": -1}, {"wallpaper": True}, {"wallpaper": "1"}, {"theme": "rainbow"}, {"theme": None},
                    {"wallpaper_custom": "yes"}, {"wallpaper_file": "../../etc/passwd"}, {"wallpaper_file": "wallpaper-1.jpg"},
                    {"wallpaper_file": "wallpaper-1700000000.jpg/../x"}, {}):
            self.assertFalse(xd.set_prefs(bad), bad)
        self.assertEqual(xd.jload(ENV["XSHELL_PREFS"], {}), pr)                                  # nothing changed by the bad ones

    def test_prefs_keep_other_settings_when_one_changes(self):
        xd.set_prefs({"wallpaper": 2, "theme": "light"})
        xd.set_prefs({"theme": "classic"})
        self.assertEqual(xd.jload(ENV["XSHELL_PREFS"], {})["wallpaper"], 2)


class InterfaceTheme(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import ast
        cls.src = open(os.path.join(BIN, "xshell-ui")).read()
        tree = ast.parse(cls.src)
        pick = lambda name: next(n.value for n in tree.body if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == name)
        cls.red = ast.literal_eval(pick("RED"))
        cls.themes = eval(compile(ast.Expression(pick("THEMES")), "themes", "eval"), {"RED": cls.red})
        cls.walls = ast.literal_eval(pick("WALLS")) if not any(isinstance(n, ast.Name) for n in ast.walk(pick("WALLS"))) else None
        cls.nwalls = len(pick("WALLS").elts)

    @staticmethod
    def rgb(c):
        import re
        c = c.strip()
        m = re.match(r"rgba?\((\d+),(\d+),(\d+)", c.replace(" ", ""))
        if m:
            return tuple(int(x) for x in m.groups())
        c = c.lstrip("#")
        c = "".join(ch * 2 for ch in c) if len(c) == 3 else c
        return tuple(int(c[i:i + 2], 16) for i in (0, 2, 4))

    def contrast(self, a, b):
        def lum(c):
            f = lambda v: v / 255 / 12.92 if v / 255 <= .03928 else ((v / 255 + .055) / 1.055) ** 2.4
            r, g, bl = (f(v) for v in self.rgb(c))
            return .2126 * r + .7152 * g + .0722 * bl
        hi, lo = sorted((lum(a), lum(b)), reverse=True)
        return (hi + .05) / (lo + .05)

    def test_both_themes_define_the_same_colours(self):
        self.assertEqual(set(self.themes), {"classic", "light"})
        self.assertEqual(set(self.themes["classic"]), set(self.themes["light"]))

    def test_every_theme_colour_is_used_by_the_stylesheet(self):
        css = self.src[self.src.index("    def apply_css"):self.src.index("    # ---------- helpers")]
        for key in self.themes["light"]:
            self.assertIn("t['" + key + "']", css, key)

    def test_light_theme_text_is_readable(self):
        t = self.themes["light"]
        for bgk, fgk in (("panel", "panel_fg"), ("apps", "apps_fg"), ("tile", "tile_fg"), ("spot", "spot_fg"), ("btn", "btn_fg"),
                         ("chip", "chip_fg"), ("entry", "entry_fg")):
            self.assertGreaterEqual(self.contrast(t[bgk], t[fgk]), 4.5, f"{bgk} / {fgk}")

    def test_light_theme_is_actually_lighter(self):
        lum = lambda c: sum(self.rgb(c)) / 3
        c, l = self.themes["classic"], self.themes["light"]
        for key in ("panel", "apps", "tile", "entry"):
            self.assertGreater(lum(l[key]), lum(c[key]), key)

    def test_classic_look_is_unchanged(self):
        c = self.themes["classic"]
        self.assertEqual((c["panel"], c["tile"], c["entry"], c["btn"], c["btn_fg"]), (self.red, "#000", "#000", "#fff", "#000"))

    def test_uploaded_wallpaper_is_scaled_to_cover_and_presets_match_the_daemon_limit(self):
        self.assertIn("background-size: cover", self.src)
        self.assertEqual(self.nwalls - 1, 5)                                  # presets 0..5, the same range set_prefs accepts

    def test_filename_rule_matches_the_daemon(self):
        import re
        ui = re.search(r'fullmatch\(r"(wallpaper-[^"]+)"', self.src).group(1)
        self.assertEqual(ui, xd.WALL_NAME.pattern.strip("^$"))

    def test_settings_has_the_new_controls(self):
        for text in ("Upload your own wallpaper", "Remove it", '"Classic"', '"Light"', "/api/wallpaper/list"):
            self.assertIn(text, self.src)


class InstallerShortcut(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.src = open(os.path.join(BIN, "xshell-ui")).read()

    def test_buttons_in_setup_and_store_only_on_the_live_usb_in_work_mode(self):
        self.assertEqual(self.src.count('btn("Install EDUDB8OS to this computer…", self.open_installer)'), 2)
        self.assertIn('self.inst_btn.set_visible(bool(self.info.get("live")) and not edu)', self.src)
        self.assertIn('self.store_inst.set_visible(bool(self.info.get("live")) and not edu)', self.src)

    def test_it_opens_the_same_installer_the_tile_does(self):
        fn = self.src[self.src.index("    def open_installer"):self.src.index("    def load_catalog")]
        self.assertIn('api("/api/launch", cmd="install")', fn)


class WinBar(unittest.TestCase):
    """The pure logic of xshell-winbar, fed a sway-shaped tree."""

    def tree(self, closed=()):
        def view(i, pid, app, name, focused=False):
            return {"id": i, "pid": pid, "app_id": app, "name": name, "focused": focused, "nodes": [], "floating_nodes": [], "type": "floating_con" if i in (12, 14) else "con"}
        ws2 = {"type": "workspace", "name": "2", "nodes": [view(11, 111, "firefox-esr", "Scratch", True)], "floating_nodes": [view(14, 114, "foot", "term")]}
        scratch = {"type": "workspace", "name": "__i3_scratch", "nodes": [], "floating_nodes": [view(12, 112, "pcmanfm", "Files")]}
        ws1 = {"type": "workspace", "name": "1", "nodes": [view(10, 100, "xshell", "EDUDB8OS")], "floating_nodes": []}
        out = {"nodes": [{"nodes": [ws1, ws2]}, {"nodes": [scratch]}]}
        return out

    def parse(self, tree):
        return wb.parse_windows(tree, shell_check=lambda pid: pid == 100)

    def test_lists_apps_skips_shell_and_marks_minimized(self):
        w = {x["id"]: x for x in self.parse(self.tree())}
        self.assertEqual(set(w), {11, 12, 14})
        self.assertTrue(w[12]["hidden"])
        self.assertFalse(w[11]["hidden"])
        self.assertTrue(w[11]["focused"])

    def test_target_follows_focus_then_last_used(self):
        wins = self.parse(self.tree())
        self.assertEqual(wb.pick_target(wins, None), 11)
        for x in wins:
            x["focused"] = False          # the bar itself has focus now
        self.assertEqual(wb.pick_target(wins, 14), 14)
        self.assertEqual(wb.pick_target(wins, 12), 11)    # 12 is minimized, so fall back to a visible app
        self.assertIsNone(wb.pick_target([], 11))

    def test_closing_last_visible_app_returns_to_desktop(self):
        wins = self.parse(self.tree())
        self.assertFalse(wb.should_go_home(wins))
        only_min = [x for x in wins if x["hidden"]]
        self.assertTrue(wb.should_go_home(only_min))      # only a minimized app remains
        self.assertTrue(wb.should_go_home([]))

    def test_floating_flag_and_size_button_label(self):
        w = {x["id"]: x for x in self.parse(self.tree())}
        self.assertFalse(w[11]["floating"])
        self.assertTrue(w[14]["floating"])
        self.assertEqual(wb.size_label(w[11]), "❐ Smaller")
        self.assertEqual(wb.size_label(w[14]), "▣ Bigger")
        self.assertEqual(wb.size_label(None), "❐ Smaller")

    def test_label(self):
        w = {"name": "foot", "title": "x" * 40, "hidden": True}
        self.assertEqual(len(wb.label_for(w)), 24)
        self.assertTrue(wb.label_for(w).startswith("– "))


class Api(unittest.TestCase):
    """Drive the real HTTP handler the way xshell-ui does."""

    @classmethod
    def setUpClass(cls):
        reset()
        if os.path.exists(ENV["XSHELL_ACC"]):
            os.remove(ENV["XSHELL_ACC"])
        cls.srv = xd.ThreadingHTTPServer(("127.0.0.1", xd.PORT), xd.H)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def post(self, path, **body):
        c = http.client.HTTPConnection("127.0.0.1", xd.PORT)
        c.request("POST", path, json.dumps(body), {"X-Token": xd.TOKEN, "Origin": f"http://127.0.0.1:{xd.PORT}", "Content-Type": "application/json"})
        return json.loads(c.getresponse().read())

    def test_shutdown_is_graceful_and_kill_stays_separate(self):
        import inspect
        src = inspect.getsource(xd.shutdown)
        self.assertIn('"poweroff"]', src)
        self.assertNotIn("--force", src)                     # a normal shutdown, not the forced one
        self.assertIn("--force", inspect.getsource(xd.kill))
        self.assertEqual(self.post("/api/shutdown"), {"ok": True})   # XSHELL_DRY is set, so nothing really happens
        self.assertEqual(self.post("/api/kill"), {"ok": True})

    def test_moretime_flow_over_http(self):
        reset()
        xd.save_acc({"name": "k", "mode": "edu", "salt": "00" * 16, "hash": "x"})
        opts = self.post("/api/moretime/options")
        self.assertFalse(opts["pin_set"])
        self.assertEqual([t["id"] for t in opts["targets"]][:1], ["firefox"])
        r = self.post("/api/moretime", pin="482915", target="firefox", minutes=15)
        self.assertFalse(r["ok"])
        self.assertIn("No Limit PIN", r["msg"])                                             # nothing can be added until a PIN exists
        xd.set_limit_pin("482915")
        before = self.post("/api/edu")["limit"]
        bad = self.post("/api/moretime", pin="000000", target="firefox", minutes=15)
        self.assertEqual((bad["ok"], bad["msg"]), (False, "Wrong PIN."))
        self.assertEqual(self.post("/api/edu")["limit"], before)                            # a wrong PIN changes nothing
        good = self.post("/api/moretime", pin="482915", target="firefox", minutes=15)
        self.assertTrue(good["ok"])
        self.assertEqual(self.post("/api/edu")["limit"], before + 15)
        self.assertFalse(self.post("/api/moretime", pin="482915", target="nope.desktop", minutes=15)["ok"])
        for _ in range(5):
            self.post("/api/moretime", pin="111111", target="firefox", minutes=15)
        locked = self.post("/api/moretime", pin="482915", target="firefox", minutes=15)
        self.assertEqual((locked["ok"], locked["locked"]), (False, True))
        xd._pinfail.update(n=0, until=0.0)

    def test_productivity_api(self):
        self.assertEqual(self.post("/api/calc", expr="3*(4+1)"), {"ok": True, "result": "15"})
        self.assertFalse(self.post("/api/calc", expr="__import__('os')")["ok"])
        self.assertTrue(self.post("/api/todos/save", items=[{"text": "Write report", "done": False}])["ok"])
        self.assertEqual(self.post("/api/todos")["items"], [{"text": "Write report", "done": False}])
        self.assertIsInstance(self.post("/api/catalog"), list)
        # never removes anything unless it is a catalog app in Work Mode (here the mode is EDU or empty, and "bash" is not a catalog app)
        self.assertEqual(self.raw("/api/uninstall", pkg="bash"), 400)
        self.assertEqual(self.raw("/api/uninstall", pkg="../../x"), 400)

    def test_deb_api_refuses_paths_outside_the_list(self):
        self.assertEqual(self.raw("/api/deb/info", path="/etc/passwd"), 400)
        self.assertEqual(self.raw("/api/deb/install", path="/etc/passwd"), 400)
        self.assertIsInstance(self.post("/api/deb/list"), list)

    def raw(self, url, **body):
        c = http.client.HTTPConnection("127.0.0.1", xd.PORT)
        c.request("POST", url, json.dumps(body), {"X-Token": xd.TOKEN, "Origin": f"http://127.0.0.1:{xd.PORT}", "Content-Type": "application/json"})
        return c.getresponse().status

    def test_flow(self):
        self.assertTrue(self.post("/api/setup", name="Kid", password="parent-pass", mode="edu")["ok"])
        self.assertFalse(self.post("/api/parent", password="nope", action="get")["ok"])
        r = self.post("/api/parent", password="parent-pass", action="limits", value={"weekday": 20, "weekend": 60})
        self.assertTrue(r["ok"])
        self.assertEqual((r["limit_weekday"], r["limit_weekend"]), (20, 60))
        r = self.post("/api/parent", password="parent-pass", action="hours", value={"enabled": True, "apps": True, "start": "00:00", "end": "00:01"})
        self.assertTrue(r["ok"])
        # bedtime is now (unless the test runs at exactly 00:00): launching must be refused
        if not xd.in_hours(xd.jload(ENV["XSHELL_EDUCFG"], {})):
            self.assertIn("bedtime", self.post("/api/launch", url="https://scratch.mit.edu")["msg"].lower())
            self.assertFalse(self.post("/api/edu")["open"])
        self.assertTrue(self.post("/api/parent", password="parent-pass", action="installs", value=False)["ok"])
        self.assertEqual(self.post("/api/search", q="tux"), [])
        self.assertFalse(self.post("/api/install", pkg="tuxpaint")["ok"])
        for _ in range(5):
            self.post("/api/parent", password="bad", action="get")
        self.assertTrue(self.post("/api/parent", password="parent-pass", action="get")["locked"])

    def test_requires_token(self):
        c = http.client.HTTPConnection("127.0.0.1", xd.PORT)
        c.request("POST", "/api/parent", "{}", {"Origin": f"http://127.0.0.1:{xd.PORT}"})
        self.assertEqual(c.getresponse().status, 403)


if __name__ == "__main__":
    unittest.main()
