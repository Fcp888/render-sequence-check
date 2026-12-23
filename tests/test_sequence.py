from __future__ import annotations

from io import StringIO
import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

from render_sequence_check.cli import main
from render_sequence_check.inspect_image import inspect_frame
from render_sequence_check.report import html_report
from render_sequence_check.sequence import compress_ranges, make_png, scan_directory, write_demo_sequence


class SequenceTests(unittest.TestCase):
    def test_compress_ranges(self):
        self.assertEqual(compress_ranges([]), [])
        self.assertEqual(compress_ranges([1, 2, 3, 7, 9, 10, 11]), ["1-3", "7", "9-11"])

    def test_clean_sequence_passes_zero_exit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for i in range(1, 6):
                (root / f"frame_{i:04d}.png").write_bytes(make_png(32, 24, (20, 40, 80), seed=i))
            buf = StringIO()
            with patch("sys.stdout", buf):
                code = main(["scan", str(root), "--start", "1", "--end", "5", "--json"])
            self.assertEqual(code, 0)
            payload = json.loads(buf.getvalue())
            self.assertEqual(payload["error_count"], 0)
            self.assertEqual(payload["warning_count"], 0)
            self.assertEqual(payload["sequences"][0]["observed_count"], 5)

    def test_explicit_start_end_flags_missing_head_and_tail(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for i in (3, 4):
                (root / f"render.{i:04d}.png").write_bytes(make_png(16, 16, (10, 20, 30), seed=i))
            res = scan_directory(root, start=1, end=6)
            seq = res["sequences"][0]
            self.assertEqual(seq["missing_ranges"], ["1-2", "5-6"])
            self.assertEqual(res["error_count"], 4)

    def test_detects_corrupt_crc_and_truncated_and_zero_byte(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            good = make_png(32, 32, (50, 60, 70), seed=1)
            (root / "shot_0001.png").write_bytes(good)
            # Zero-byte
            (root / "shot_0002.png").write_bytes(b"")
            # Truncated
            (root / "shot_0003.png").write_bytes(good[:-10])
            # Bit flip inside IDAT CRC
            corrupt = bytearray(good)
            corrupt[-15] ^= 0xFF
            (root / "shot_0004.png").write_bytes(bytes(corrupt))
            res = scan_directory(root)
            codes = {f["code"] for f in res["sequences"][0]["findings"]}
            self.assertIn("zero_byte", codes)
            self.assertIn("corrupt", codes)
            self.assertEqual(res["error_count"], 3)

    def test_detects_size_mode_padding_duplicate_and_identical_prev(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            base = make_png(32, 24, (10, 20, 30), seed=1)
            (root / "a_0001.png").write_bytes(base)
            (root / "a_0002.png").write_bytes(base)  # identical prev
            (root / "a_0003.png").write_bytes(make_png(16, 24, (10, 20, 30), seed=3))  # size mismatch
            (root / "a_0004.png").write_bytes(make_png(32, 24, (10, 20, 30), alpha=True, seed=4))  # mode mismatch
            (root / "a_5.png").write_bytes(make_png(32, 24, (10, 20, 30), seed=5))  # padding mismatch
            (root / "a_0005.png").write_bytes(make_png(32, 24, (10, 20, 30), seed=6))  # duplicate number
            res = scan_directory(root, check_duplicates=True)
            codes = {f["code"] for f in res["sequences"][0]["findings"]}
            self.assertTrue(
                {"identical_prev", "size_mismatch", "mode_mismatch", "padding_mismatch", "duplicate_number"}.issubset(codes),
                f"missing expected codes from {codes}",
            )

    def test_jpeg_tiff_webp_bmp_header_checks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Minimal valid JPEG marker sequence (SOI + SOF0 [len=17] + SOS + EOI)
            sof0 = b"\xff\xc0" + struct.pack(">HBHHB", 17, 8, 24, 32, 3) + b"\x01\x11\x00\x02\x11\x01\x03\x11\x01"
            jpg = b"\xff\xd8" + sof0 + b"\xff\xda\x00\x08\x01\x01\x00\x00\x3f\x00\x00\xff\xd9"
            jpg_path = root / "clip_0001.jpg"
            jpg_path.write_bytes(jpg)
            info = inspect_frame(jpg_path)
            self.assertTrue(info.ok)
            self.assertEqual((info.width, info.height, info.mode), (32, 24, "YCBCR8"))

            # Truncated JPEG without EOI must fail
            bad_jpg = root / "clip_0002.jpg"
            bad_jpg.write_bytes(jpg[:-2])
            self.assertFalse(inspect_frame(bad_jpg).ok)

            # Minimal little-endian TIFF header (width=40, height=30, 8-bit, 3 samples)
            entries = (
                struct.pack("<HHII", 256, 4, 1, 40)
                + struct.pack("<HHII", 257, 4, 1, 30)
                + struct.pack("<HHIHH", 258, 3, 1, 8, 0)
                + struct.pack("<HHIHH", 277, 3, 1, 3, 0)
            )
            tiff = b"II" + struct.pack("<HI", 42, 8) + struct.pack("<H", 4) + entries + b"\x00\x00\x00\x00"
            tiff_path = root / "t_0001.tif"
            tiff_path.write_bytes(tiff)
            ti = inspect_frame(tiff_path)
            self.assertTrue(ti.ok)
            self.assertEqual((ti.width, ti.height, ti.mode), (40, 30, "CH3x8"))

            # Minimal BMP (BITMAPINFOHEADER 16x12 24bpp)
            dib = struct.pack("<IiiHHIIIIII", 40, 16, 12, 1, 24, 0, 576, 0, 0, 0, 0)
            bmp = b"BM" + struct.pack("<IHHI", 54 + 576, 0, 0, 54) + dib + b"\x00" * 576
            bmp_path = root / "b_0001.bmp"
            bmp_path.write_bytes(bmp)
            bi = inspect_frame(bmp_path)
            self.assertTrue(bi.ok)
            self.assertEqual((bi.width, bi.height, bi.mode), (16, 12, "BPP24"))

            # Minimal WebP VP8X header (64x48 with alpha)
            vp8x = b"VP8X" + struct.pack("<I", 10) + bytes([0x10, 0, 0, 0]) + (63).to_bytes(3, "little") + (47).to_bytes(3, "little")
            webp = b"RIFF" + struct.pack("<I", 4 + len(vp8x)) + b"WEBP" + vp8x
            webp_path = root / "w_0001.webp"
            webp_path.write_bytes(webp)
            wi = inspect_frame(webp_path)
            self.assertTrue(wi.ok)
            self.assertEqual((wi.width, wi.height, wi.mode), (64, 48, "RGBA"))

    def test_demo_report_is_csp_safe_and_escapes_html(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "seq_demo"
            write_demo_sequence(root, 60)
            res = scan_directory(root)
            self.assertEqual(res["sequences"][0]["missing_ranges"], ["12-14"])
            self.assertGreaterEqual(res["error_count"], 4)
            injected = dict(res, directory="seq_<script>alert(1)</script>")
            html = html_report(injected)
            self.assertIn("default-src 'none'", html)
            self.assertNotIn("<script>", html)
            self.assertIn("&lt;script&gt;", html)
            out = Path(tmp) / "report.html"
            buf = StringIO()
            with patch("sys.stdout", buf):
                code = main(["scan", str(root), "--report", str(out), "--no-color"])
            self.assertEqual(code, 1)
            self.assertTrue(out.exists())
            # Refuses overwrite without --force
            err = StringIO()
            with patch("sys.stderr", err):
                code2 = main(["scan", str(root), "--report", str(out)])
            self.assertEqual(code2, 2)


if __name__ == "__main__":
    unittest.main()
