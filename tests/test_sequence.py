from __future__ import annotations

from contextlib import contextmanager
from io import StringIO
import json
from pathlib import Path
import shutil
import struct
import sys
import unittest
from unittest.mock import patch
from uuid import uuid4

# Both unittest discovery modes should exercise this checkout without installation.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from render_sequence_check.cli import main
from render_sequence_check.inspect_image import _inspect_exr, _inspect_tiff, inspect_frame
from render_sequence_check.report import html_report
from render_sequence_check.sequence import compress_ranges, make_png, scan_directory, write_demo_sequence


@contextmanager
def fixture_dir():
    # Inherit checkout permissions even under restricted Windows test runners.
    root = Path(__file__).parent / f"fixtures-{uuid4().hex}"
    root.mkdir()
    try:
        yield root
    finally:
        shutil.rmtree(root)


def attribute(name, kind, payload):
    return name + b"\0" + kind + b"\0" + struct.pack("<i", len(payload)) + payload


def exr(channels=(b"B", b"G", b"R"), compression=3, flags=0):
    record = struct.pack("<iB3xii", 1, 0, 1, 1)
    chlist = b"".join(name + b"\0" + record for name in channels) + b"\0"
    return (
        b"\x76\x2f\x31\x01" + struct.pack("<I", 2 | flags)
        + attribute(b"comments", b"string", b"unknown\0attribute")
        + attribute(b"dataWindow", b"box2i", struct.pack("<4i", -4, 2, 35, 31))
        + attribute(b"compression", b"compression", bytes([compression]))
        + attribute(b"channels", b"chlist", chlist)
        + b"\0"
    )


def bigtiff(endian, samples=3):
    def pack(fmt, *values):
        return struct.pack(endian + fmt, *values)

    bom = b"II" if endian == "<" else b"MM"
    bits = pack(f"{samples}H", *([16] * samples))
    # 16-byte header + 8-byte count + four 20-byte entries + 8-byte next IFD.
    slot = bits.ljust(8, b"\0") if len(bits) <= 8 else pack("Q", 112)
    return (
        bom + pack("HHHQQ", 43, 8, 0, 16, 4)
        + pack("HHQQ", 256, 16, 1, 2**32 + 42)
        + pack("HHQI4x", 257, 4, 1, 30)
        + pack("HHQ", 258, 3, samples) + slot
        + pack("HHQH6x", 277, 3, 1, samples)
        + pack("Q", 0) + (bits if len(bits) > 8 else b"")
    )


class HeaderTests(unittest.TestCase):
    def test_exr_scan_and_channel_comparison(self):
        with fixture_dir() as root:
            (root / "pass_01.EXR").write_bytes(exr())
            (root / "pass_02.exr").write_bytes(exr((b"R", b"G", b"B"), 4))
            (root / "pass_03.exr").write_bytes(exr((b"A", b"B", b"G", b"R")))
            (root / "pass_04.exr").write_bytes(exr()[:-1])
            seq = scan_directory(root, full_decode=True)["sequences"][0]
            self.assertEqual(seq["majority_size"], "40x30")
            self.assertEqual(seq["majority_mode"], "RGB HALF")
            files = [f["files"][0] for f in seq["frames"]]
            self.assertEqual([f["compression"] for f in files[:3]], ["ZIP", "PIZ", "ZIP"])
            self.assertEqual(files[2]["mode"], "RGBA HALF")
            self.assertEqual([(f["frame"], f["code"]) for f in seq["findings"]],
                             [(3, "mode_mismatch"), (4, "corrupt")])
            self.assertIn("truncated", files[3]["error"])

    def test_exr_flags_and_multipart_terminators(self):
        tiled = exr((b"layer." + b"x" * 32,), flags=0x600)
        self.assertEqual(_inspect_exr(tiled, len(tiled)).layout, "tiled")
        parts = exr(flags=0x1000) + exr((b"Z",))[8:] + b"\0"
        info = _inspect_exr(parts, len(parts))
        self.assertTrue(info.ok, info.error)
        self.assertIn("multipart", info.layout)
        self.assertEqual(info.mode, "RGB HALF")
        for cut in (1, 2, 10):
            self.assertFalse(_inspect_exr(parts[:-cut], len(parts) - cut).ok)

    def test_exr_every_header_truncation(self):
        data = exr()
        for cut in range(len(data)):
            with self.subTest(cut=cut):
                info = _inspect_exr(data[:cut], cut)
                self.assertFalse(info.ok)
                self.assertIn("truncated", info.error)

    def test_exr_invalid_fields(self):
        data = exr()
        invalid = [
            b"bad!" + data[4:], data[:4] + b"\x03" + data[5:], exr(flags=0x2000),
            exr(flags=0x1200), exr(compression=255), exr(()), exr((b"Z", b"Z")),
            exr((b"a" * 32,)), data.replace(b"box2i", b"wrong"),
            data.replace(struct.pack("<4i", -4, 2, 35, 31), struct.pack("<4i", 1, 1, 0, 2)),
            data.replace(b"dataWindow", b"otherValue"),
            data[:8] + b"x\0int\0\xff\xff\xff\xff" + data[8:],
            data[:8] + attribute(b"channels", b"chlist", b"R\0short") + data[8:],
            data[:-2] + b"Z\0",
        ]
        for idx, buf in enumerate(invalid):
            with self.subTest(case=idx):
                self.assertFalse(_inspect_exr(buf, len(buf)).ok)

    def test_exr_mixed_channels_and_terminal_controls(self):
        data = exr((b"Y", b"Z", b"\x1b[31m"))
        data = data.replace(b"Z\0\x01", b"Z\0\x02")
        info = _inspect_exr(data, len(data))
        self.assertTrue(info.ok, info.error)
        self.assertIn("Y HALF", info.mode)
        self.assertIn("Z FLOAT", info.mode)
        self.assertNotIn("\x1b", info.mode)

    def test_bigtiff_endianness_inline_and_external_bits(self):
        with fixture_dir() as root:
            path = root / "shot_0001.tiff"
            for endian in ("<", ">"):
                for samples in (3, 4, 5):
                    with self.subTest(endian=endian, samples=samples):
                        path.write_bytes(bigtiff(endian, samples))
                        info = inspect_frame(path)
                        self.assertTrue(info.ok, info.error)
                        self.assertEqual((info.fmt, info.width, info.height, info.mode),
                                         ("tiff", 2**32 + 42, 30, f"CH{samples}x16"))

    def test_bigtiff_bounds(self):
        data = bigtiff("<", 5)
        for cut in range(len(data)):
            with self.subTest(cut=cut):
                self.assertFalse(_inspect_tiff(data[:cut], cut).ok)
        # Offset width, reserved, first IFD, entry count, value count, data offset, next IFD.
        for pos, fmt, value in [(4, "H", 4), (6, "H", 1), (8, "Q", 0), (8, "Q", 2**32 + 16),
                                (16, "Q", 2**63), (68, "Q", 2**63), (76, "Q", 2**32 + 112),
                                (104, "Q", 2**63)]:
            with self.subTest(pos=pos, value=value):
                buf = bytearray(data)
                struct.pack_into("<" + fmt, buf, pos, value)
                self.assertFalse(_inspect_tiff(buf, len(buf)).ok)

    def test_bigtiff_64_bit_strip_and_tile_bounds(self):
        for offsets, lengths in ((273, 279), (324, 325)):
            # Two LONG8 arrays after a six-entry IFD, then eight bytes of data.
            data = (
                bigtiff("<")[:16] + struct.pack("<Q", 6) + bigtiff("<")[24:104]
                + struct.pack("<HHQQ", offsets, 16, 2, 152)
                + struct.pack("<HHQQ", lengths, 16, 2, 168)
                + struct.pack("<5Q", 0, 184, 188, 4, 4) + b"abcdefgh"
            )
            self.assertTrue(_inspect_tiff(data, len(data)).ok)
            for pos in (160, 176):
                buf = bytearray(data)
                buf[pos + 4] = 1  # only the high 32 bits change
                self.assertFalse(_inspect_tiff(buf, len(buf)).ok)

    def test_oversized_raster_is_rejected_before_read(self):
        with fixture_dir() as root:
            path = root / "huge_0001.png"
            path.write_bytes(make_png(8, 8, (1, 2, 3)))
            real_stat = path.stat()

            class FakeStat:
                st_size = 128 * 1024 * 1024 + 1
                st_mode = real_stat.st_mode

            def fake_read_bytes(self):
                raise AssertionError("read_bytes should not be called for oversized raster")

            with patch.object(Path, "stat", return_value=FakeStat()), patch.object(Path, "read_bytes", fake_read_bytes):
                info = inspect_frame(path)
            self.assertFalse(info.ok)
            self.assertIn("too large", (info.error or "").lower())
            self.assertEqual(info.size_bytes, 128 * 1024 * 1024 + 1)


class SequenceTests(unittest.TestCase):
    def test_compress_ranges(self):
        self.assertEqual(compress_ranges([]), [])
        self.assertEqual(compress_ranges([1, 2, 3, 7, 9, 10, 11]), ["1-3", "7", "9-11"])

    def test_clean_sequence_passes_zero_exit(self):
        with fixture_dir() as root:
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
        with fixture_dir() as root:
            for i in (3, 4):
                (root / f"render.{i:04d}.png").write_bytes(make_png(16, 16, (10, 20, 30), seed=i))
            res = scan_directory(root, start=1, end=6)
            seq = res["sequences"][0]
            self.assertEqual(seq["missing_ranges"], ["1-2", "5-6"])
            self.assertEqual(res["error_count"], 4)

    def test_detects_corrupt_crc_and_truncated_and_zero_byte(self):
        with fixture_dir() as root:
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
        with fixture_dir() as root:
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
        with fixture_dir() as root:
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

    def test_report_filters_cells_rows_and_sequences(self):
        with fixture_dir() as root:
            (root / "a_01.exr").write_bytes(exr())
            (root / "a_03.exr").write_bytes(exr())
            (root / "a_3.exr").write_bytes(b"")
            (root / "b_01.exr").write_bytes(exr())
            html = html_report(scan_directory(root))
            self.assertEqual(html.count('type="radio" name="filter"'), 4)
            self.assertIn('id="all" checked', html)
            for key, label in (("error", "Errors"), ("warn", "Warnings"), ("missing", "Missing frames")):
                self.assertIn(f'<label for="{key}">{label}</label>', html)
                self.assertIn(f'#{key}:checked ~ .results [data-match]:not([data-match~="{key}"])', html)
            self.assertIn('class="card" data-match="error missing warn"', html)
            self.assertIn('class="card" data-match=""', html)
            self.assertIn('class="cell missing" data-match="error missing"', html)
            self.assertIn('class="cell error" data-match="error warn"', html)
            for tags in ("error", "error missing", "warn"):
                self.assertIn(f'<tr data-match="{tags}">', html)
            self.assertIn("No matching findings.", html)

    def test_report_escapes_exr_channels_and_finding_text(self):
        with fixture_dir() as root:
            (root / "a_1.exr").write_bytes(exr())
            (root / "a_2.exr").write_bytes(exr((b'"><script>&',)))
            html = html_report(scan_directory(root))
            self.assertIn("default-src 'none'", html)
            self.assertNotIn("script-src", html)
            self.assertNotRegex(html.lower(), r"<(script|link|img)\b|url\(")
            self.assertIn("&quot;&gt;&lt;script&gt;&amp; HALF", html)
            self.assertIn("ZIP · scanline", html)
            self.assertIn("mode_mismatch", html)

    def test_demo_report_is_csp_safe_and_escapes_html(self):
        with fixture_dir() as tmp:
            root = tmp / "seq_demo"
            write_demo_sequence(root, 60)
            res = scan_directory(root)
            self.assertEqual(res["sequences"][0]["missing_ranges"], ["12-14"])
            self.assertGreaterEqual(res["error_count"], 4)
            injected = dict(res, directory="seq_<script>alert(1)</script>")
            html = html_report(injected)
            self.assertIn("default-src 'none'", html)
            self.assertNotIn("<script>", html)
            self.assertIn("&lt;script&gt;", html)
            out = tmp / "report.html"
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


class UxAndRegressionTests(unittest.TestCase):
    def test_help_epilog_includes_copy_paste_examples(self):
        for argv in (["--help"], ["scan", "--help"]):
            with self.subTest(argv=argv):
                out = StringIO()
                with patch("sys.stdout", out), self.assertRaises(SystemExit) as ctx:
                    main(argv)
                self.assertEqual(ctx.exception.code, 0)
                text = out.getvalue()
                self.assertIn("--start 1001 --end 1120", text)
                self.assertIn("--decode --check-duplicates", text)
                self.assertIn("--report timeline.html", text)
                self.assertIn("--json", text)

    def test_missing_dir_and_file_path_errors_are_actionable(self):
        with fixture_dir() as root:
            missing = root / "does_not_exist"
            err = StringIO()
            with patch("sys.stderr", err):
                self.assertEqual(main(["scan", str(missing)]), 2)
            self.assertIn("directory not found", err.getvalue())
            self.assertNotIn("Traceback", err.getvalue())

            file_path = root / "single.png"
            file_path.write_bytes(make_png(8, 8, (1, 2, 3)))
            err2 = StringIO()
            with patch("sys.stderr", err2):
                self.assertEqual(main(["scan", str(file_path)]), 2)
            self.assertIn("not a directory", err2.getvalue())

            # JSON error output stays pure JSON on stdout
            out_json = StringIO()
            with patch("sys.stdout", out_json):
                self.assertEqual(main(["scan", str(missing), "--json"]), 2)
            payload = json.loads(out_json.getvalue())
            self.assertIn("directory not found", payload["error"])

    def test_empty_and_unnumbered_folders_show_next_steps(self):
        with fixture_dir() as root:
            out = StringIO()
            with patch("sys.stdout", out):
                self.assertEqual(main(["scan", str(root), "--no-color"]), 0)
            self.assertIn("NEXT STEPS", out.getvalue())
            self.assertIn("Supported extensions:", out.getvalue())

            (root / "hero.png").write_bytes(make_png(8, 8, (10, 20, 30)))
            out2 = StringIO()
            with patch("sys.stdout", out2):
                self.assertEqual(main(["scan", str(root), "--no-color"]), 0)
            self.assertIn("hero.png", out2.getvalue())
            self.assertIn("without trailing frame numbers", out2.getvalue())

    def test_next_steps_lists_copy_paste_missing_and_corrupt_ranges(self):
        with fixture_dir() as root:
            good = make_png(16, 16, (20, 30, 40), seed=1)
            for num in (1001, 1002, 1003, 1008, 1018, 1020):
                (root / f"shot_{num}.png").write_bytes(good)
            (root / "shot_1009.png").write_bytes(good[:-8])
            out = StringIO()
            with patch("sys.stdout", out):
                self.assertEqual(main(["scan", str(root), "--start", "1001", "--end", "1020", "--no-color"]), 1)
            text = out.getvalue()
            self.assertIn("Re-render missing frames (shot_): 1004-1007, 1010-1017, 1019", text)
            self.assertIn("Re-render corrupt/zero-byte frames (shot_): 1009", text)

    def test_pillow_missing_warning_and_honest_flag(self):
        with fixture_dir() as root:
            (root / "ok_0001.png").write_bytes(make_png(16, 16, (10, 20, 30)))
            out, err = StringIO(), StringIO()
            with (
                patch("importlib.util.find_spec", return_value=None),
                patch("render_sequence_check.inspect_image._decode_with_pillow", side_effect=lambda p, info, s: info),
                patch("sys.stdout", out),
                patch("sys.stderr", err),
            ):
                code = main(["scan", str(root), "--decode", "--no-color"])
            self.assertEqual(code, 0)
            self.assertIn("render-sequence-check[full]", err.getvalue())
            self.assertIn("pip install pillow", err.getvalue())
            self.assertIn("Pixel decode skipped: Pillow is not installed", out.getvalue())

            out_json, err_json = StringIO(), StringIO()
            with (
                patch("importlib.util.find_spec", return_value=None),
                patch("render_sequence_check.inspect_image._decode_with_pillow", side_effect=lambda p, info, s: info),
                patch("sys.stdout", out_json),
                patch("sys.stderr", err_json),
            ):
                code_json = main(["scan", str(root), "--decode", "--json"])
            self.assertEqual(code_json, 0)
            payload = json.loads(out_json.getvalue())
            self.assertTrue(payload["decode_requested"])
            self.assertFalse(payload["full_decode"])

    def test_appledouble_skipped_and_nfc_normalized(self):
        import unicodedata

        with fixture_dir() as root:
            nfc = unicodedata.normalize("NFC", "café_")
            nfd = unicodedata.normalize("NFD", "café_")
            (root / f"{nfc}0001.png").write_bytes(make_png(16, 16, (10, 20, 30), seed=1))
            (root / f"{nfd}0002.png").write_bytes(make_png(16, 16, (10, 20, 30), seed=2))
            (root / "._café_0001.png").write_bytes(b"appledouble junk")
            res = scan_directory(root)
            self.assertEqual(res["sequence_count"], 1)
            self.assertEqual(res["sequences"][0]["observed_count"], 2)
            self.assertEqual(res["error_count"], 0)

    def test_unsupported_ext_warns_without_polluting_json(self):
        with fixture_dir() as root:
            (root / "ok_0001.png").write_bytes(make_png(16, 16, (10, 20, 30)))
            out, err = StringIO(), StringIO()
            with patch("sys.stdout", out), patch("sys.stderr", err):
                code = main(["scan", str(root), "--ext", "png,tga", "--json"])
            self.assertEqual(code, 0)
            self.assertIn(".tga", err.getvalue())
            payload = json.loads(out.getvalue())
            self.assertEqual(payload["sequence_count"], 1)

    def test_report_dir_path_error_and_direct_module_imports(self):
        with fixture_dir() as root:
            (root / "ok_0001.png").write_bytes(make_png(16, 16, (10, 20, 30)))
            err = StringIO()
            with patch("sys.stderr", err):
                self.assertEqual(main(["scan", str(root), "--report", str(root)]), 2)
            self.assertIn("is a directory", err.getvalue())

        from render_sequence_check import hdr_headers, raster_headers

        self.assertIs(hdr_headers._inspect_exr, _inspect_exr)
        self.assertIs(hdr_headers._inspect_tiff, _inspect_tiff)
        self.assertTrue(callable(raster_headers._inspect_png))


if __name__ == "__main__":
    unittest.main()
