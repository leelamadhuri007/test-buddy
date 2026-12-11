"""Stage 9 in the web app: the device list, Maestro import and export, gestures in plans and in the recorder.
From web/backend:

    ..\\..\\.venv\\Scripts\\python -m unittest tests.test_stage9 -v
"""
import tempfile
import unittest
from unittest import mock

from testbuddy.devices import Device
from testbuddy.drivers.fake import FakeDriver
from testbuddy_web.app import create_app

from test_api import GOOD, SHOP, fake_doctor, logged_in

FLOW = """appId: com.saucelabs.mydemoapp.android
name: Imported login
---
- launchApp
- tapOn:
    id: "menuIV"
- tapOn: "Log In"
- tapOn:
    id: "passwordET"
- inputText: ${TB_DEMO_PASSWORD}
- takeScreenshot: x
"""

GESTURE_APP = {"start": "catalog", "screens": {"catalog": {"elements": [
    {"id": "productTV", "text": "Products"},
    {"id": "photo", "text": "Photo 1", "on": {"long_press": {"sets": {"menuTV": "Menu open"}},
                                             "double_tap": {"sets": {"menuTV": "Liked"}}}},
    {"id": "menuTV", "text": "-"}, {"id": "deleteBt", "text": "Delete"}],
    "on": {"swipe_left": {"sets": {"photo": "Photo 2"}}}}}}


class DeviceAndMaestroTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app = create_app(self.tmp.name, driver_factory=lambda p, s: FakeDriver(GESTURE_APP), doctor=fake_doctor)
        self.c = logged_in(self.app)

    def tearDown(self):
        for t in self.app.state.manager.threads:
            t.join(10)
        self.tmp.cleanup()

    def test_device_list(self):
        found = [Device("emulator-5554", "device", model="sdk gphone", kind="emulator", android="14"),
                 Device("R58M123", "unauthorized")]
        with mock.patch("testbuddy.devices.list_devices", return_value=found):
            r = self.c.get("/api/devices").json()
        self.assertEqual([(d["udid"], d["ready"]) for d in r["devices"]], [("emulator-5554", True), ("R58M123", False)])
        self.assertEqual(r["devices"][0]["label"], "sdk gphone (emulator, Android 14)")
        self.assertIn("Allow USB debugging", r["devices"][1]["problem"])
        self.assertEqual(r["help"], "")
        with mock.patch("testbuddy.devices.list_devices", return_value=[]):
            self.assertIn("No Android device is connected", self.c.get("/api/devices").json()["help"])

    def test_import_a_maestro_flow(self):
        r = self.c.post("/api/plans/import-maestro", json={"flow": FLOW})
        self.assertEqual(r.status_code, 201, r.text)
        body = r.json()
        self.assertEqual(body["steps"], 3)
        self.assertEqual(body["notes"], ["command 6 (takeScreenshot): not converted (Test Buddy has no such step)."])
        plan = self.c.get(f"/api/plans/{body['id']}").json()["plan"]
        self.assertEqual(plan["name"], "Imported login")
        self.assertEqual(plan["steps"][-1], {"action": "type", "target": "id=passwordET", "value": "env:TB_DEMO_PASSWORD"})
        self.assertIn("plan.import", [a["action"] for a in self.c.get("/api/audit").json()])
        bad = self.c.post("/api/plans/import-maestro", json={"flow": "appId: x\n---\n- runFlow: a.yaml"})
        self.assertEqual(bad.status_code, 422)
        self.assertIn("No steps could be converted", bad.json()["detail"]["errors"][0])

    def test_viewers_cannot_import(self):
        self.c.post("/api/users", json={"username": "vic", "role": "viewer", "password": "viewer words 9902",
                                        "projects": [1]})
        vic = logged_in(self.app, "vic", "viewer words 9902")
        self.assertEqual(vic.post("/api/plans/import-maestro", json={"flow": FLOW}).status_code, 403)
        self.assertEqual(vic.get("/api/devices").status_code, 200)

    def test_maestro_export_download(self):
        pid = self.c.post("/api/plans", json={"plan": GOOD}).json()["id"]
        self.assertIn("maestro", [f["id"] for f in self.c.get("/api/export-formats?platform=android").json()])
        r = self.c.get(f"/api/plans/{pid}/export?to=maestro")
        self.assertEqual(r.status_code, 200)
        self.assertIn(".yaml", r.headers["content-disposition"])
        self.assertIn("appId:", r.text)

    def test_gesture_plan_runs(self):
        plan = {"name": "Gestures", "app": {"package": "com.example.shop"}, "steps": [
            {"action": "swipe", "value": "left"}, {"action": "check", "target": "id=photo", "value": "Photo 2"},
            {"action": "long_press", "target": "id=photo"}, {"action": "check", "target": "id=menuTV", "value": "Menu open"}]}
        pid = self.c.post("/api/plans", json={"plan": plan}).json()["id"]
        run_id = self.c.post(f"/api/plans/{pid}/run").json()["run_id"]
        for t in self.app.state.manager.threads:
            t.join(20)
        self.assertEqual(self.c.get(f"/api/runs/{run_id}").json()["status"], "PASSED")
        bad = self.c.post("/api/plans", json={"plan": {**plan, "steps": [{"action": "pinch", "value": "wide"}]}})
        self.assertEqual(bad.status_code, 422)

    def test_recorder_gestures(self):
        r = self.c.post("/api/recorder/start", json={"package": "com.example.shop"})
        self.assertEqual(r.status_code, 200, r.text)
        state = r.json()
        photo = next(e for e in state["elements"] if e["locator"] == "id=photo")
        x, y = (photo["box"][0] + photo["box"][2]) / 2, (photo["box"][1] + photo["box"][3]) / 2
        self.c.post("/api/recorder/action", json={"kind": "long_press", "x": x, "y": y})
        self.c.post("/api/recorder/action", json={"kind": "double_tap", "x": x, "y": y})
        self.c.post("/api/recorder/action", json={"kind": "swipe_left"})
        delete = next(e for e in state["elements"] if e["locator"] == "id=deleteBt")
        dx, dy = (delete["box"][0] + delete["box"][2]) / 2, (delete["box"][1] + delete["box"][3]) / 2
        ask = self.c.post("/api/recorder/action", json={"kind": "long_press", "x": dx, "y": dy}).json()
        self.assertEqual(ask["needs_confirm"]["kind"], "long_press")         # risky: asks first
        steps = self.c.post("/api/recorder/action", json={"kind": "refresh"}).json()["steps"]
        self.assertEqual([(s["action"], s.get("target", ""), s.get("value", "")) for s in steps],
                         [("long_press", "id=photo", "1"), ("double_tap", "id=photo", ""), ("swipe", "", "left")])
        self.c.post("/api/recorder/stop")


if __name__ == "__main__":
    unittest.main()
