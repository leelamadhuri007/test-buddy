"""Stage 9: touch gestures, real phones (the device list and its messages), Maestro flows both ways.

Most tests need no device: the fake device, a fake Appium server on this computer, and adb output as text.
On a computer with an emulator or phone, set TB_TEST_DEVICE=emulator-5554 (and Appium running) to also run the
gesture example on it; add TB_TEST_MAESTRO=<path to maestro or maestro.bat> to run the exported flows in Maestro.
"""
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from testbuddy.cli import main
from testbuddy.devices import Device, choose, explain_install_error, list_devices, parse_adb_devices
from testbuddy.doctor import android_devices, ios_check
from testbuddy.drivers import DriverError
from testbuddy.drivers.android import AndroidDriver
from testbuddy.drivers.fake import FakeDriver
from testbuddy.export import export_plan
from testbuddy.locators import Locator, parse_locator
from testbuddy.maestro import MaestroError, flow_to_plan, plan_to_flow
from testbuddy.plan import PlanError, load_plan, plan_from_dict
from testbuddy.runner import run_plan
from testbuddy.safety import needs_approval

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"

GALLERY = {"start": "list", "screens": {
    "list": {"on": {"swipe_up": {"sets": {"title": "Further down"}}, "pinch_out": {"sets": {"zoom": "big"}}},
             "elements": [{"id": "title", "text": "Top"}, {"id": "zoom", "text": "small"},
                          {"id": "photo", "text": "Photo 1",
                           "on": {"swipe_left": {"sets": {"photo": "Photo 2"}},
                                  "long_press": {"goto": "menu"}, "double_tap": {"sets": {"liked": "yes"}}}},
                          {"id": "liked", "text": "no"}, {"id": "card", "text": "Card"},
                          {"id": "bin", "text": "Bin", "on": {"drop": {"sets": {"bin": "Bin (1)"}}}}]},
    "menu": {"elements": [{"id": "share", "text": "Share"}]}}}


def android(*steps, name="Gestures"):
    return plan_from_dict({"name": name, "app": {"package": "com.example.gallery"}, "steps": list(steps)})


class GesturePlanTests(unittest.TestCase):
    def test_good_gestures_pass_the_plan_check(self):
        p = android({"action": "swipe", "value": "up"}, {"action": "swipe", "value": "left", "target": "id=photo"},
                    {"action": "long_press", "target": "id=photo"}, {"action": "long_press", "target": "id=photo",
                                                                     "value": "2.5"},
                    {"action": "double_tap", "target": "text=Photo 1"},
                    {"action": "drag", "target": "id=card", "value": "id=bin"}, {"action": "pinch", "value": "out"})
        self.assertEqual([s.summary() for s in p.steps], [
            "Swipe up", "Swipe left on id=photo", "Long press id=photo", "Long press id=photo for 2.5s",
            "Double tap text=Photo 1", "Drag id=card to id=bin", "Zoom in"])

    def test_bad_gestures_are_explained(self):
        cases = [({"action": "swipe", "value": "sideways"}, "up, down, left or right"),
                 ({"action": "swipe"}, "up, down, left or right"),
                 ({"action": "pinch", "value": "wide"}, "out (zoom in) or in (zoom out)"),
                 ({"action": "long_press", "target": "id=x", "value": "60"}, "from 0 to 10"),
                 ({"action": "long_press"}, "'target' is missing"),
                 ({"action": "drag", "target": "id=card"}, "where to drop it"),
                 ({"action": "drag", "target": "id=card", "value": "bin"}, "where to drop it"),
                 ({"action": "double_tap", "target": "nonsense"}, "is not a locator")]
        for step, words in cases:
            with self.subTest(step=step), self.assertRaises(PlanError) as e:
                android(step)
            self.assertIn(words, str(e.exception))

    def test_gestures_are_only_for_apps(self):
        with self.assertRaises(PlanError) as e:
            plan_from_dict({"name": "w", "platform": "web", "app": {"url": "http://x/"},
                            "steps": [{"action": "swipe", "value": "up"}]})
        self.assertIn("gestures are only for Android and iPhone apps", str(e.exception))

    def test_risky_gestures_need_approval(self):
        p = android({"action": "long_press", "target": "text=Delete account"},
                    {"action": "double_tap", "target": "id=payNowBtn"},
                    {"action": "drag", "target": "id=card", "value": "id=bin", "description": "Drag to delete"},
                    {"action": "swipe", "value": "left", "target": "id=photo"})
        self.assertEqual([needs_approval(s) for s in p.steps],
                         ["deletes or resets something", "moves money", "deletes or resets something", None])


class GestureRunTests(unittest.TestCase):
    def setUp(self):
        self.out = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.out, ignore_errors=True)

    def test_gestures_run_on_the_fake_device(self):
        p = android({"action": "swipe", "value": "up"}, {"action": "check", "target": "id=title", "value": "Further down"},
                    {"action": "swipe", "value": "left", "target": "id=photo"},
                    {"action": "check", "target": "id=photo", "value": "Photo 2"},
                    {"action": "double_tap", "target": "id=photo"},
                    {"action": "check", "target": "id=liked", "value": "yes"},
                    {"action": "drag", "target": "id=card", "value": "id=bin"},
                    {"action": "check", "target": "id=bin", "value": "Bin (1)"},
                    {"action": "pinch", "value": "out"}, {"action": "check", "target": "id=zoom", "value": "big"},
                    {"action": "long_press", "target": "id=photo", "value": "1.5"},
                    {"action": "check", "target": "text=Share"})
        d = FakeDriver(GALLERY)
        r = run_plan(p, d, out_root=self.out, timeout=1)
        self.assertEqual(r.status, "PASSED", [s.message for s in r.steps])
        self.assertIn(("drag", "id=card", "id=bin"), d.actions)
        self.assertIn(("long_press", "id=photo", 1.5), d.actions)

    def test_missing_element_for_a_gesture_fails_the_step(self):
        r = run_plan(android({"action": "long_press", "target": "id=nothere"}), FakeDriver(GALLERY),
                     out_root=self.out, timeout=1)
        self.assertEqual(r.status, "FAILED")
        self.assertIn("id=nothere", r.steps[0].message)

    def test_risky_gesture_is_blocked_without_approval(self):
        app = json.loads(json.dumps(GALLERY))
        app["screens"]["list"]["elements"].append({"id": "deleteBtn", "text": "Delete"})
        r = run_plan(android({"action": "long_press", "target": "id=deleteBtn"}), FakeDriver(app),
                     out_root=self.out, timeout=1)
        self.assertEqual(r.status, "BLOCKED")


# ------------------------------------------------------------------------- a fake Appium server

class FakeAppium(BaseHTTPRequestHandler):
    """Answers the few Appium calls the Android driver makes, and remembers the gesture commands."""
    calls: list = []
    elements = {"login-title": {"clickable": "false", "rect": {"x": 0, "y": 0, "width": 100, "height": 50}},
                "login-button": {"clickable": "true", "rect": {"x": 0, "y": 500, "width": 100, "height": 50}}}

    def log_message(self, *a):
        pass

    def answer(self, value, code=200):
        body = json.dumps({"value": value}).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        FakeAppium.calls.append((self.path, body))
        if self.path == "/session":
            return self.answer({"sessionId": "s1", "capabilities": {"deviceName": "fake"}})
        if self.path.endswith("/elements"):
            key = "element-6066-11e4-a52e-4f735466cecf"
            return self.answer([{key: "login-title"}, {key: "login-button"}])
        return self.answer(None)

    def do_GET(self):
        FakeAppium.calls.append((self.path, None))
        parts = self.path.split("/")
        if "attribute" in parts:
            return self.answer(self.elements[parts[4]][parts[-1]])
        if self.path.endswith("/rect"):
            return self.answer(self.elements[parts[4]]["rect"] if parts[3] == "element" else
                               {"width": 1000, "height": 2000})
        return self.answer(None)

    def do_DELETE(self):
        return self.answer(None)


class AndroidDriverTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeAppium)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def driver(self):
        FakeAppium.calls = []
        d = AndroidDriver(server=self.url, app_package="com.example", check_device=False)
        d.start()
        return d

    def commands(self):
        return [(b["script"], b["args"][0]) for p, b in FakeAppium.calls if p.endswith("/execute/sync")]

    def test_tap_prefers_the_element_that_can_be_tapped(self):
        d = self.driver()
        d.tap(Locator("text", "Login"), 1)
        self.assertIn(("/session/s1/element/login-button/click", {}), FakeAppium.calls)
        d.tap(Locator("text", "Login", 2), 1)                      # a position given: exactly that one
        d.tap(Locator("id", "loginTV"), 1)                         # ids: the first, as before
        clicks = [p for p, _ in FakeAppium.calls if p.endswith("/click")]
        self.assertEqual(clicks, ["/session/s1/element/login-button/click"] * 2
                         + ["/session/s1/element/login-title/click"])

    def test_gestures_send_uiautomator2_commands(self):
        d = self.driver()
        d.long_press(Locator("text", "Login"), 2, 1)
        d.double_tap(Locator("id", "x"), 1)
        d.drag(Locator("id", "x"), Locator("id", "y", 2), 1)
        d.pinch("out", None, 1)
        d.pinch("in", Locator("id", "x"), 1)
        self.assertEqual(self.commands(), [
            ("mobile: longClickGesture", {"elementId": "login-button", "duration": 2000}),
            ("mobile: doubleClickGesture", {"elementId": "login-title"}),
            ("mobile: dragGesture", {"elementId": "login-title", "endX": 50, "endY": 525}),
            ("mobile: pinchOpenGesture", {"left": 100, "top": 400, "width": 800, "height": 1200, "percent": 0.75}),
            ("mobile: pinchCloseGesture", {"elementId": "login-title", "percent": 0.75})])

    def test_swipe_moves_a_finger_the_right_way(self):
        d = self.driver()
        for direction in ("up", "down", "left", "right"):
            d.swipe(direction)
        d.swipe("left", Locator("id", "x"), 1)
        moves = [b["actions"][0]["actions"] for p, b in FakeAppium.calls if p.endswith("/actions")]
        points = [((m[0]["x"], m[0]["y"]), (m[3]["x"], m[3]["y"])) for m in moves]
        self.assertEqual(points, [((500, 1420), (500, 580)), ((500, 580), (500, 1420)),
                                  ((780, 1000), (220, 1000)), ((220, 1000), (780, 1000)),
                                  ((85, 25), (15, 25))])

    def test_device_is_checked_before_appium(self):
        d = AndroidDriver(server=self.url, app_package="com.example")
        with mock.patch("testbuddy.drivers.android.shutil.which", return_value="adb"), \
                mock.patch("testbuddy.drivers.android.list_devices",
                           return_value=[Device("R58M123", "unauthorized", model="SM-G991B")]), \
                self.assertRaises(DriverError) as e:
            d.start()
        self.assertIn("tap Allow", str(e.exception))
        FakeAppium.calls = []
        with mock.patch("testbuddy.drivers.android.shutil.which", return_value="adb"), \
                mock.patch("testbuddy.drivers.android.list_devices",
                           return_value=[Device("R58M123", "device", model="SM-G991B")]):
            info = d.start()
        self.assertEqual(info["kind"], "real phone")
        caps = FakeAppium.calls[0][1]["capabilities"]["alwaysMatch"]
        self.assertEqual(caps["appium:udid"], "R58M123")             # the only phone, chosen for Appium


class DeviceListTests(unittest.TestCase):
    ADB = """List of devices attached
emulator-5554          device product:sdk_gphone64_x86_64 model:sdk_gphone64_x86_64 device:emu64xa transport_id:1
R58M123ABC             device usb:1-1 product:o1sxeea model:SM_G991B device:o1s transport_id:3
ZY22GHK                unauthorized usb:1-2 transport_id:4
192.168.1.23:5555      device product:raven model:Pixel_6_Pro device:raven transport_id:5
adb-1A2B._adb-tls-connect._tcp offline transport_id:6
0123456789ABCDEF       no permissions (user in plugdev group; are your udev rules wrong?); see [http://developer.android.com/tools/device.html]
"""

    def test_reads_adb_output(self):
        ds = parse_adb_devices(self.ADB)
        self.assertEqual([(d.udid, d.state, d.kind, d.wifi) for d in ds], [
            ("emulator-5554", "device", "emulator", False), ("R58M123ABC", "device", "phone", False),
            ("ZY22GHK", "unauthorized", "phone", False), ("192.168.1.23:5555", "device", "phone", True),
            ("adb-1A2B._adb-tls-connect._tcp", "offline", "phone", True),
            ("0123456789ABCDEF", "no permissions", "phone", False)])
        self.assertEqual(ds[1].label(), "SM G991B (phone)")
        self.assertEqual(ds[3].label(), "Pixel 6 Pro (phone over Wi-Fi)")
        self.assertIn("Allow USB debugging", ds[2].problem)
        self.assertEqual(parse_adb_devices("List of devices attached\n\n"), [])

    def test_choose_explains_what_to_do(self):
        ds = parse_adb_devices(self.ADB)
        self.assertEqual(choose("R58M123ABC", ds).udid, "R58M123ABC")
        for udid, devices, words in [
                ("", [], "No Android device is connected"),
                ("", ds, "Several devices are connected"),
                ("ZY22GHK", ds, "Allow USB debugging"),
                ("NOPE", ds, "The device NOPE is not connected. Connected now:"),
                ("", [d for d in ds if d.udid == "adb-1A2B._adb-tls-connect._tcp"], "unplug it and plug it in")]:
            with self.subTest(udid=udid, words=words), self.assertRaises(DriverError) as e:
                choose(udid, devices)
            self.assertIn(words, str(e.exception))
        self.assertEqual(choose("", ds[:1]).udid, "emulator-5554")

    def test_install_problems_on_real_phones(self):
        self.assertIn("Install via USB", explain_install_error(
            "Error executing adbExec. Failure [INSTALL_FAILED_USER_RESTRICTED: Install canceled by user]"))
        self.assertIn("uninstall it", explain_install_error("INSTALL_FAILED_UPDATE_INCOMPATIBLE: signatures"))
        self.assertEqual(explain_install_error("something else"), "")

    def test_devices_command(self):
        ds = parse_adb_devices(self.ADB)[:3]
        with mock.patch("testbuddy.cli.shutil.which", return_value="adb"), \
                mock.patch("testbuddy.devices.list_devices", return_value=ds), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main(["devices"]), 0)
        text = out.getvalue()
        self.assertIn("[NOT READY] ZY22GHK", text)
        self.assertIn("Several devices are ready", text)


class ProgramOutputTests(unittest.TestCase):
    """adb and Appium write UTF-8, whatever the language of Windows. A real program prints the bytes here, so that they
    are read as they are from adb. (On Linux and Mac, text is UTF-8 anyway: there only the broken bytes show a mistake.)"""

    def printing(self, answer):
        """A stand-in for subprocess.run: answer(the command) gives the bytes that the program prints."""
        real = subprocess.run

        def run(command, **kw):
            code = f"import sys; sys.stdout.buffer.write({answer(command)!r})"
            return real([sys.executable, "-c", code], **kw)
        return mock.patch("subprocess.run", run)

    def phone(self, maker, model=b"M1"):
        def answer(command):
            if "devices" in command:
                return b"List of devices attached\nR58M123 device usb:1-1 model:" + model + b" transport_id:3\n"
            return (b"15" if "ro.build.version.release" in command else maker) + b"\n"
        with mock.patch("shutil.which", return_value="adb"), self.printing(answer):
            return list_devices()

    def test_phone_makers_in_any_language(self):
        for maker in ("Samsung", "M\u00fcller", "\u5c0f\u7c73"):                        # the last one: Xiaomi, in Chinese
            with self.subTest(maker=ascii(maker)):
                [phone] = self.phone(maker.encode("utf-8"), model=maker.encode("utf-8"))
                self.assertEqual((phone.udid, phone.state, phone.manufacturer, phone.model, phone.android),
                                 ("R58M123", "device", maker, maker, "15"))
                self.assertEqual(phone.label(), f"{maker} {maker} (phone, Android 15)")

    def test_broken_characters_do_not_hide_the_phone(self):
        [phone] = self.phone(b"Good\xff\x90Phone", model=b"M\x81")
        self.assertEqual((phone.udid, phone.ready, phone.android), ("R58M123", True, "15"))
        self.assertEqual((phone.manufacturer, phone.model), ("Good\ufffd\ufffdphone", "M\ufffd"))

    def test_the_check_command_reads_adb_the_same_way(self):
        out = "List of devices attached\nR58M123\tdevice\n\u5c0f\u7c73-1\tdevice\nM\u00fcller\toffline\n".encode("utf-8")
        with mock.patch("shutil.which", return_value="adb"), self.printing(lambda command: out + b"bad\x81\tdevice\n"):
            self.assertEqual(android_devices(), ["R58M123", "\u5c0f\u7c73-1", "bad\ufffd"])

    def test_the_appium_driver_list(self):
        for name in ("M\u00fcller".encode("utf-8"), "\u5c0f\u7c73".encode("utf-8"), b"\xff\x81"):
            for driver, ok in ((b"xcuitest", True), (b"uiautomator2", None)):
                out = b'{"' + driver + b'": {"installPath": "/Users/' + name + b'/.appium"}}'
                with self.subTest(name=name, driver=driver), mock.patch("shutil.which", return_value="xcrun"), \
                        mock.patch("sys.platform", "darwin"), self.printing(lambda command: out):
                    self.assertIs(ios_check()["ok"], ok)


class MaestroTests(unittest.TestCase):
    def test_export_the_examples(self):
        flow = plan_to_flow(load_plan(EXAMPLES / "demo-cart.json"))
        self.assertIn('appId: "com.saucelabs.mydemoapp.android"', flow)
        self.assertIn('- inputText: "${TB_DEMO_PASSWORD}"', flow)
        self.assertIn("maestro test -e TB_DEMO_PASSWORD=... <this file>", flow)
        self.assertIn("    clearState: true", flow)
        gestures = plan_to_flow(load_plan(EXAMPLES / "demo-gestures.json"))
        self.assertIn('    start: "50%, 71%"', gestures)
        self.assertIn("- longPressOn:", gestures)
        self.assertIn("    from:\n        id: \"productRV\"", gestures)
        name, text = export_plan(load_plan(EXAMPLES / "demo-cart-wrong.json"), "maestro")
        self.assertTrue(name.endswith(".yaml"))
        self.assertIn('name: "Cart badge check (deliberately wrong - expects 2)"', text)

    def test_text_is_matched_exactly_and_steps_maestro_lacks_are_refused(self):
        flow = plan_to_flow(android({"action": "tap", "target": "text=Total (1.5 $)|2"},
                                    {"action": "check", "target": "textcontains=a+b"}))
        self.assertIn('text: "Total \\\\(1\\\\.5 \\\\$\\\\)"', flow)
        self.assertIn("    index: 1", flow)
        self.assertIn('text: ".*a\\\\+b.*"', flow)
        for step, words in [({"action": "drag", "target": "id=a", "value": "id=b"}, "no drag or pinch"),
                            ({"action": "pinch", "value": "in"}, "no drag or pinch"),
                            ({"action": "tap", "target": "xpath=//a"}, "xpath= locators"),
                            ({"action": "check", "target": "text=Total", "value": "5"}, "use an id= locator")]:
            with self.subTest(step=step), self.assertRaises(MaestroError) as e:
                plan_to_flow(android(step))
            self.assertIn(words, str(e.exception))

    def test_risky_steps_are_guarded(self):
        flow = plan_to_flow(android({"action": "tap", "target": "id=checkoutBtn"}))
        self.assertIn("${typeof TB_APPROVE_RISKY !== 'undefined' && TB_APPROVE_RISKY == 'yes'}", flow)
        self.assertNotIn("env:", flow)                              # a default here would win over -e

    def test_import_a_handwritten_flow(self):
        plan, notes = flow_to_plan("""appId: com.example.app
---
- launchApp
- tapOn: "Log In"
- tapOn:
    id: "com.example.app:id/passwordET"
- inputText: ${SECRET_PASS}
- assertVisible:
    id: "cartTV"
    text: "1"
- assertVisible: ".*Backpack.*"
- scroll
- swipe:
    start: 90%, 50%
    end: 10%, 50%
- pressKey: Back
- takeScreenshot: x
- waitForAnimationToEnd
""", name="mine")
        self.assertEqual(plan["name"], "mine")
        self.assertEqual(plan["steps"], [
            {"action": "tap", "target": "text=Log In"},
            {"action": "type", "target": "id=passwordET", "value": "env:SECRET_PASS"},
            {"action": "check", "target": "id=cartTV", "value": "1"},
            {"action": "check", "target": "textcontains=Backpack"},
            {"action": "swipe", "value": "up"}, {"action": "swipe", "value": "left"}, {"action": "back"},
            {"action": "wait", "value": "2"}])
        self.assertEqual(notes, ["command 10 (takeScreenshot): not converted (Test Buddy has no such step)."])

    def test_import_problems(self):
        for text, words in [("a: [", "not valid YAML"), ("just: a map", "does not look like a Maestro flow"),
                            ("appId: x\n---\n- inputText: hi", "tap the field first"),
                            ("appId: x\n---\n- runFlow: a.yaml", "No steps could be converted"),
                            ("appId: x\n---\n- tapOn:\n    text: 'Item [0-9]+'", "cannot be turned into")]:
            with self.subTest(text=text), self.assertRaises(MaestroError) as e:
                flow_to_plan(text)
            self.assertIn(words, str(e.exception))

    def test_round_trip(self):
        for example in ("demo-cart.json", "demo-gestures.json"):
            original = load_plan(EXAMPLES / example)
            plan, notes = flow_to_plan(plan_to_flow(original))
            self.assertEqual(notes, [])
            back = plan_from_dict(plan)
            same = lambda t: str(parse_locator(t)) if "=" in t else t    # id=x|1 is the same as id=x
            self.assertEqual([(s.action, same(s.target), s.value) for s in back.steps],
                             [(s.action, same(s.target), s.value if s.action != "long_press" else "")
                              for s in original.steps])

    def test_import_and_export_commands(self):
        out = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, out, True)
        with contextlib.redirect_stdout(io.StringIO()) as text:
            self.assertEqual(main(["export", str(EXAMPLES / "demo-gestures.json"), "--to", "maestro", "--out", out]), 0)
            flow = next(Path(out).glob("*.yaml"))
            self.assertEqual(main(["import", str(flow), "--out", out]), 0)
            self.assertEqual(main(["import", str(flow), "--out", out]), 3)                # no overwrite
        self.assertIn("Wrote", text.getvalue())
        self.assertEqual(len(load_plan(next(Path(out).glob("*.json"))).steps), 11)


class GestureExportTests(unittest.TestCase):
    def test_appium_exports_have_the_gestures(self):
        plan = load_plan(EXAMPLES / "demo-gestures.json")
        name, code = export_plan(plan, "appium-python")
        compile(code, name, "exec")
        self.assertIn('swipe(driver, "up", find(driver, AppiumBy.ID', code)
        self.assertIn('"mobile: longClickGesture"', code)
        java = export_plan(plan, "appium-java")[1]
        self.assertIn('swipe("down", find(', java)
        self.assertIn("import org.openqa.selenium.interactions.PointerInput;", java)
        self.assertIn('getMethod("getId")', java)                 # java-client 11 elements: no RemoteWebElement cast
        self.assertNotIn("(RemoteWebElement)", java)
        plain = export_plan(load_plan(EXAMPLES / "demo-cart.json"), "appium-java")[1]
        self.assertNotIn("PointerInput", plain)                     # helpers only when gestures are used


@unittest.skipUnless(os.environ.get("TB_TEST_DEVICE"), "set TB_TEST_DEVICE (and run Appium) to test on a device")
class OnDeviceTests(unittest.TestCase):
    """The gesture example on a real emulator or phone with the Sauce Labs demo app installed."""

    def test_gesture_example_passes(self):
        from testbuddy.drivers import driver_for
        out = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, out, True)
        plan = load_plan(EXAMPLES / "demo-gestures.json")
        r = run_plan(plan, driver_for(plan, udid=os.environ["TB_TEST_DEVICE"]), out_root=out, timeout=15)
        self.assertEqual(r.status, "PASSED", [s.message for s in r.steps if s.message])

    @unittest.skipUnless(os.environ.get("TB_TEST_MAESTRO"), "set TB_TEST_MAESTRO to the maestro program")
    def test_exported_flows_run_in_maestro(self):
        out = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, out, True)
        env = {**os.environ, "MAESTRO_CLI_NO_ANALYTICS": "1"}
        for example, passes in (("demo-gestures.json", True), ("demo-cart-wrong.json", False)):
            name, flow = export_plan(load_plan(EXAMPLES / example), "maestro")
            (Path(out) / name).write_text(flow, encoding="utf-8")
            r = subprocess.run([os.environ["TB_TEST_MAESTRO"], "--device", os.environ["TB_TEST_DEVICE"], "test",
                                str(Path(out) / name)], capture_output=True, text=True, env=env, timeout=600)
            self.assertEqual(r.returncode == 0, passes, r.stdout[-1500:])


if __name__ == "__main__":
    unittest.main()
