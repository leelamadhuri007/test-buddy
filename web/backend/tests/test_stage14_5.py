"""Stage 14.5 in the web app: download a plan as a Cucumber zip in a built-in step style. From web/backend:

    ..\\..\\.venv\\Scripts\\python -m unittest tests.test_stage14_5 -v
"""
import io
import tempfile
import unittest
import zipfile

from testbuddy.drivers.fake import FakeDriver
from testbuddy_web.app import create_app

from test_api import GOOD, RISKY, SHOP, fake_doctor, logged_in


class CucumberExportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app = create_app(self.tmp.name, driver_factory=lambda p, s: FakeDriver(SHOP), doctor=fake_doctor)
        self.c = logged_in(self.app)

    def tearDown(self):
        self.tmp.cleanup()

    def feature(self, response):
        with zipfile.ZipFile(io.BytesIO(response.content)) as z:
            return z.read(next(n for n in z.namelist() if n.endswith(".feature"))).decode()

    def test_styles_and_formats_are_listed(self):
        styles = self.c.get("/api/cucumber-styles").json()
        self.assertEqual([s["id"] for s in styles], ["plain", "actor"])
        self.assertEqual(styles[1]["actor"], "the user")
        android = self.c.get("/api/export-formats?platform=android").json()
        self.assertTrue(next(f for f in android if f["id"] == "cucumber-java")["styles"])

    def test_download_in_each_style(self):
        pid = self.c.post("/api/plans", json={"plan": GOOD}).json()["id"]
        r = self.c.get(f"/api/plans/{pid}/export?to=cucumber-java")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.headers["content-type"], "application/zip")
        self.assertIn('filename="add_backpack-cucumber.zip"', r.headers["content-disposition"])
        self.assertIn('When I tap "Product icon"', self.feature(r))
        r = self.c.get(f"/api/plans/{pid}/export?to=cucumber-java&style=actor&actor=customer")
        feature = self.feature(r)
        self.assertIn('When customer clicks on "Product icon"', feature)
        self.assertIn("Scenario Outline: [<tcId>] Add backpack on Android", feature)

    def test_risky_plan_and_bad_requests(self):
        pid = self.c.post("/api/plans", json={"plan": RISKY}).json()["id"]
        feature = self.feature(self.c.get(f"/api/plans/{pid}/export?to=cucumber-java"))
        self.assertIn("a person approved the risky step", feature)
        # The server never reads a style file named in a request.
        r = self.c.get(f"/api/plans/{pid}/export?to=cucumber-java&style=C:/Windows/win.ini")
        self.assertEqual(r.status_code, 422)
        self.assertIn("Unknown step style", r.json()["detail"]["errors"][0])
        r = self.c.get(f"/api/plans/{pid}/export?to=cucumber-java&style=actor&actor=" + "x" * 41)
        self.assertEqual(r.status_code, 422)
        r = self.c.get(f'/api/plans/{pid}/export?to=cucumber-java&style=actor&actor=a"b')
        self.assertEqual(r.status_code, 422)
        self.assertIn("actor cannot contain quotes", r.json()["detail"]["errors"][0])


if __name__ == "__main__":
    unittest.main()
