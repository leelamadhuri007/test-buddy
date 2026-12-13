"""Screenshot comparison reads PNG only, decided by the file's content: the web app's comparison (testbuddy/visual.py)
and the command-line one (qa-tools/visual_diff.py). Every file here is called .png, whatever it really is.

    cd engine
    python -m unittest tests.test_visual_png
"""
import importlib.util
import io
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
QA = ROOT / "qa-tools"
HAS_PILLOW = importlib.util.find_spec("PIL") is not None
SIGNATURE = b"\x89PNG\r\n\x1a\n"
SVG = b'<?xml version="1.0"?><svg xmlns="http://www.w3.org/2000/svg" width="9" height="9"><script>alert(1)</script></svg>'


def chunk(kind, body):
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))


def png(width, height, depth=8, colour=2, interlace=0, data=None, channels=3):
    """A hand-made PNG: the header can promise another size than the pixels it holds."""
    if data is None:
        data = (b"\0" + b"\xff" * (width * channels * depth // 8)) * height
    return (SIGNATURE + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, depth, colour, 0, 0, interlace))
            + chunk(b"IDAT", zlib.compress(data)) + chunk(b"IEND", b""))


def damaged():
    """{name: bytes}: PNGs that are cut off, altered, empty or lying."""
    good = png(60, 90)
    return {"empty": b"", "only the signature": SIGNATURE, "cut in the header": good[:12], "cut in the pixels": good[:60],
            "changed pixels": good[:50] + b"\xff" * 12 + good[62:], "text": b"this is not an image",
            "no pixels": SIGNATURE + chunk(b"IHDR", struct.pack(">IIBBBBB", 9, 9, 8, 2, 0, 0, 0)) + chunk(b"IEND", b""),
            "fewer pixels than promised": png(60, 90, data=b"\0" * 100), "size 0": png(0, 0, data=b"\0")}


def other_formats():
    """{format: bytes} of real images in other formats, written by Pillow."""
    from PIL import Image, features
    image, out = Image.new("RGB", (60, 90), "white"), {"SVG": SVG}
    names = ["JPEG", "GIF", "BMP", "TIFF", "PPM", "EPS", "ICO"] + (["WEBP"] if features.check("webp") else [])
    for name in names:
        buffer = io.BytesIO()
        image.save(buffer, name)
        out[name] = buffer.getvalue()
    return out


class Files(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def file(self, name, data):
        path = self.dir / name
        path.write_bytes(data)
        return path


@unittest.skipUnless(HAS_PILLOW, "Pillow is not installed")
class WebComparisonTests(Files):
    def setUp(self):
        super().setUp()
        from testbuddy import visual
        self.visual = visual
        self.good = self.file("good.png", png(60, 90))

    def refused(self, data, text):
        bad = self.file("bad.png", data)
        for a, b, which in ((self.good, bad, "current"), (bad, self.good, "baseline")):
            with self.assertRaises(self.visual.ImageError) as e:
                self.visual.compare(a, b, self.dir / "diff.png")
            self.assertIn(f"the {which} screenshot", str(e.exception))
            self.assertIn(text, str(e.exception))
            self.assertNotIn(str(self.dir), str(e.exception))                 # no path in what the page shows
            self.assertFalse((self.dir / "diff.png").exists())

    def test_png_files_of_every_kind_are_compared(self):
        from PIL import Image
        for mode in ("RGB", "RGBA", "L", "LA", "P", "1", "I;16"):
            Image.new(mode, (60, 90)).save(self.dir / "a.png")
            result = self.visual.compare(self.dir / "a.png", self.dir / "a.png", self.dir / "diff.png")
            self.assertFalse(result["changed"], mode)
            self.assertTrue((self.dir / "diff.png").read_bytes().startswith(SIGNATURE), mode)

    def test_the_content_counts_not_the_name(self):
        renamed = self.file("screenshot.jpg", png(60, 90))
        self.assertFalse(self.visual.compare(self.good, renamed)["changed"])

    def test_a_difference_is_still_found(self):
        black = self.file("black.png", png(60, 90, data=(b"\0" + b"\0" * 180) * 90))
        self.assertTrue(self.visual.compare(self.good, black)["changed"])

    def test_other_formats_called_png_are_refused(self):
        for name, data in other_formats().items():
            with self.subTest(name):
                self.refused(data, "not a PNG image")

    def test_pillow_never_sees_another_format(self):
        from PIL import Image
        for name, data in other_formats().items():
            with self.subTest(name), mock.patch.object(Image, "open") as pillow:
                with self.assertRaises(self.visual.ImageError):
                    self.visual._open_png(self.file("bad.png", data), "current")
                pillow.assert_not_called()

    def test_damaged_files_are_refused(self):
        for name, data in damaged().items():
            with self.subTest(name):
                self.refused(data, "PNG image" if not data.startswith(SIGNATURE) else "damaged or cannot be read")

    def test_a_png_signature_in_front_of_something_else_is_refused(self):
        for data in (SVG, b"GIF89a" + b"\0" * 50, b"%!PS-Adobe-3.0 EPSF-3.0\n"):
            self.refused(SIGNATURE + data, "damaged or cannot be read")

    def test_a_huge_image_is_refused_before_it_is_unpacked(self):
        from PIL import Image
        for width, height in ((10_000, 5_001), (60_000, 60_000)):
            with mock.patch.object(Image.Image, "convert") as unpack:
                with self.assertRaises(self.visual.ImageError) as e:
                    self.visual._open_png(self.file("bad.png", png(width, height, data=b"\0")), "current")
            self.assertIn("too large", str(e.exception))
            unpack.assert_not_called()

    def test_a_missing_file_or_a_folder_is_refused(self):
        for path in (self.dir / "nothing.png", self.dir):
            with self.assertRaises(self.visual.ImageError) as e:
                self.visual.compare(self.good, path)
            self.assertNotIn(str(self.dir), str(e.exception))


class CommandLineComparisonTests(Files):
    """qa-tools/visual_diff.py and its own PNG reader (standard library only)."""

    def setUp(self):
        super().setUp()
        with mock.patch.object(sys, "path", [str(QA), *sys.path]):
            import png_io
            import visual_diff
        self.png_io, self.diff = png_io, visual_diff
        self.good = self.file("good.png", png(60, 90))

    def refused(self, data):
        bad, same = self.file("bad.png", data), self.file("same.png", data)
        for a, b in ((self.good, bad), (bad, self.good), (bad, same)):        # also two identical files
            with self.assertRaises(self.png_io.PngError):
                self.diff.pixel_changes(str(a), str(b), 0, 0)

    def test_png_files_are_compared(self):
        black = self.file("black.png", png(60, 90, data=(b"\0" + b"\0" * 180) * 90))
        self.assertEqual(self.diff.pixel_changes(str(self.good), str(self.good), 0, 0)[0], 0)
        self.assertGreater(self.diff.pixel_changes(str(self.good), str(black), 0, 0)[0], 0)

    def test_identical_png_files_of_any_kind_are_no_change(self):
        for name, data in {"16 bit": png(60, 90, depth=16), "interlaced": png(60, 90, interlace=1)}.items():
            with self.subTest(name):
                path = str(self.file("a.png", data))
                self.assertEqual(self.diff.pixel_changes(path, path, 0, 0)[0], 0)

    @unittest.skipUnless(HAS_PILLOW, "Pillow is not installed")
    def test_other_formats_called_png_are_refused(self):
        for name, data in other_formats().items():
            with self.subTest(name):
                self.refused(data)

    def test_damaged_files_are_refused(self):
        for name, data in damaged().items():
            if name in ("fewer pixels than promised", "size 0"):              # a correct file, but not its content
                with self.subTest(name), self.assertRaises(self.png_io.PngError):
                    self.diff.pixel_changes(str(self.good), str(self.file("bad.png", data)), 0, 0)
                continue
            with self.subTest(name):
                self.refused(data)

    def test_a_huge_image_is_refused_and_a_zip_bomb_is_not_unpacked(self):
        with self.assertRaises(self.png_io.PngError) as e:
            self.png_io.read_grey(self.file("huge.png", png(60_000, 60_000, data=b"\0")))
        self.assertIn("too large", str(e.exception))
        bomb = self.file("bomb.png", png(60, 90, data=b"\0" * 50_000_000))   # 60 x 90 pixels, 50 MB of data
        *_, raw = self.png_io._unpack(bomb.read_bytes())
        self.assertEqual(len(raw), 90 * (1 + 60 * 3))

    def test_a_colour_outside_the_palette_is_refused(self):
        data = (SIGNATURE + chunk(b"IHDR", struct.pack(">IIBBBBB", 2, 1, 8, 3, 0, 0, 0)) + chunk(b"PLTE", b"\0\0\0")
                + chunk(b"IDAT", zlib.compress(b"\0\0\xff")) + chunk(b"IEND", b""))
        with self.assertRaises(self.png_io.PngError):
            self.png_io.read_grey(self.file("palette.png", data))

    def test_the_report_says_so_and_does_not_include_the_file(self):
        for folder, data in (("base", png(60, 90)), ("now", SVG)):
            (self.dir / folder).mkdir()
            (self.dir / folder / "01.png").write_bytes(data)
            (self.dir / folder / "01.xml").write_text('<hierarchy><node resource-id="a:id/x" class="android.widget.TextView" '
                                                      'text="Hi" bounds="[0,0][50,50]"/></hierarchy>', encoding="utf-8")
        out, page = self.dir / "out.md", self.dir / "out.html"
        r = subprocess.run([sys.executable, str(QA / "visual_diff.py"), str(self.dir / "base"), str(self.dir / "now"),
                            "--out", str(out), "--html", str(page)], capture_output=True, text=True, timeout=60)
        self.assertNotIn("Traceback", r.stderr)
        self.assertIn("screenshot not compared: not a PNG file", out.read_text(encoding="utf-8"))
        html = page.read_text(encoding="utf-8")
        self.assertIn("not a PNG image", html)
        self.assertEqual(html.count("data:image/png;base64,"), 1)             # only the real PNG


if __name__ == "__main__":
    unittest.main()
