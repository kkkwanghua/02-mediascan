#!/usr/bin/env python3
"""Unit tests for MediaScan v1.5.0 core engine and GUI helpers."""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest import mock
import zipfile

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import drop_target  # noqa: E402
import media_checker as mc  # noqa: E402
import media_checker_ui as mc_ui  # noqa: E402
from version import VERSION  # noqa: E402


class TestScanDurationConfig(unittest.TestCase):
    def test_version_bumped(self):
        self.assertEqual(VERSION, "1.6.0")

    def test_normalize_max_scan_minutes(self):
        self.assertEqual(mc.normalize_max_scan_minutes(5), 5)
        self.assertEqual(mc.normalize_max_scan_minutes(1), 1)
        self.assertEqual(mc.normalize_max_scan_minutes(90), 90)
        self.assertEqual(mc.normalize_max_scan_minutes(120), 90)
        self.assertIsNone(mc.normalize_max_scan_minutes(0))
        self.assertIsNone(mc.normalize_max_scan_minutes(-5))
        self.assertIsNone(mc.normalize_max_scan_minutes(None))

    def test_format_scan_window_label(self):
        self.assertIn("前 5 分钟", mc.format_scan_window_label(5))
        self.assertIn("全片", mc.format_scan_window_label(None))
        self.assertIn("全片", mc.format_scan_window_label(0))

    def test_build_ffmpeg_scan_cmd_respects_duration_limit(self):
        with mock.patch.object(mc.MediaChecker, "_check_ffmpeg"):
            checker_5m = mc.MediaChecker(max_scan_minutes=5, scan_profile="fast", ffmpeg_threads=3)
            cmd_5m = checker_5m._build_ffmpeg_scan_cmd("clip.mov", checker_5m._get_filter_chain(), [], 300)
            self.assertIn("-t", cmd_5m)
            self.assertEqual(cmd_5m[cmd_5m.index("-t") + 1], "300")
            self.assertIn("-skip_frame", cmd_5m)
            self.assertEqual(cmd_5m[cmd_5m.index("-skip_frame") + 1], "noref")
            self.assertIn("-sn", cmd_5m)
            self.assertIn("-dn", cmd_5m)
            self.assertEqual(cmd_5m[cmd_5m.index("-threads") + 1], "3")
            self.assertNotIn("metadata=print", checker_5m._get_filter_chain())

            checker_turbo = mc.MediaChecker(max_scan_minutes=5, scan_profile="turbo")
            cmd_turbo = checker_turbo._build_ffmpeg_scan_cmd("clip.mov", checker_turbo._get_filter_chain(), [], 300)
            self.assertIn("-skip_frame", cmd_turbo)
            self.assertEqual(cmd_turbo[cmd_turbo.index("-skip_frame") + 1], "nokey")

            checker_full = mc.MediaChecker(max_scan_minutes=0, scan_profile="full")
            self.assertIsNone(checker_full.max_scan_minutes)
            cmd_full = checker_full._build_ffmpeg_scan_cmd("clip.mov", checker_full._get_filter_chain(), [], None)
            self.assertNotIn("-t", cmd_full)
            self.assertNotIn("-skip_frame", cmd_full)

    def test_smart_concurrency_and_ffmpeg_threads_budget(self):
        gb = 1024 ** 3
        self.assertEqual(mc.recommend_worker_count([2 * gb], cpu_count=20), 8)
        self.assertEqual(mc.recommend_worker_count([2 * gb], cpu_count=8), 4)
        self.assertEqual(mc.recommend_worker_count([150 * gb], cpu_count=20), 2)
        self.assertEqual(mc.recommend_worker_count([350 * gb], cpu_count=20), 1)
        self.assertEqual(mc.compute_ffmpeg_threads(8, cpu_count=20), 2)
        self.assertEqual(mc.compute_ffmpeg_threads(1, cpu_count=20), 8)


class TestFFmpegStreamAnalyzer(unittest.TestCase):
    def test_filename_containing_corrupt_does_not_false_positive(self):
        analyzer = mc.FFmpegStreamAnalyzer(
            issue_stop_threshold=10,
            input_path="/Volumes/RAID/corrupt_test_clip_tearing.mp4",
        )
        analyzer.feed_line(
            "stderr",
            "Input #0, mov,mp4, from '/Volumes/RAID/corrupt_test_clip_tearing.mp4':",
        )
        analyzer.feed_line(
            "stderr",
            "  Metadata: title : corrupt_test_clip_tearing.mp4",
        )
        analyzer.feed_line(
            "stderr",
            "frame=  120 fps=60 q=-0.0 size=N/A time=00:00:05.00 bitrate=N/A",
        )
        self.assertEqual(analyzer.decoding_error_types, set())
        self.assertEqual(analyzer.tear_count, 0)
        self.assertEqual(analyzer.abort_issue_count, 0)
        self.assertFalse(analyzer.should_abort())

    def test_decoding_error_captures_nearest_progress_timecode(self):
        abort_sig = threading.Event()
        analyzer = mc.FFmpegStreamAnalyzer(
            issue_stop_threshold=2,
            input_path="/tmp/sample.mp4",
            abort_signal=abort_sig,
        )
        analyzer.feed_line("stderr", "frame=  100 fps=50 time=00:01:23.45 bitrate=N/A")
        analyzer.feed_line("stderr", "[h264 @ 0x1234] error decoding MB 12 34")
        self.assertIn("解码错误", analyzer.decoding_error_types)
        self.assertIn("00:01:23.45", analyzer.corrupted_timecodes)
        self.assertFalse(analyzer.should_abort())

        analyzer.feed_line("stderr", "frame=  150 fps=50 time=00:02:10.00 bitrate=N/A")
        analyzer.feed_line("stderr", "[h264 @ 0x1234] Invalid data found when processing input")
        self.assertTrue(analyzer.should_abort())
        self.assertTrue(abort_sig.is_set())
        self.assertEqual(sorted(analyzer.corrupted_timecodes), ["00:01:23.45", "00:02:10.00"])

    def test_long_black_fade_and_single_tout_do_not_abort(self):
        analyzer = mc.FFmpegStreamAnalyzer(
            issue_stop_threshold=2,
            black_fragment_min_duration=0.10,
            black_fragment_max_duration=0.90,
        )
        # Normal 3-second fade to black should NOT increment abort count
        analyzer.feed_line("stderr", "[blackdetect] black_start:0.0 black_end:3.2 black_duration:3.2")
        analyzer.feed_line("stderr", "[blackdetect] black_start:10.0 black_end:12.5 black_duration:2.5")
        # Minor signalstats tout lines should NOT trigger early abort
        for _ in range(5):
            analyzer.feed_line("stdout", "lavfi.signalstats.tout=1")
            analyzer.feed_line("stdout", "lavfi.signalstats.YAVG=82.5")
        self.assertEqual(len(analyzer.black_segments), 2)
        self.assertEqual(analyzer.tout_count, 5)
        self.assertEqual(analyzer.abort_issue_count, 0)
        self.assertFalse(analyzer.should_abort())

        # Two short fragmented black flashes SHOULD trigger threshold=2
        analyzer.feed_line("stderr", "[blackdetect] black_start:20.0 black_end:20.25 black_duration:0.25")
        analyzer.feed_line("stderr", "[blackdetect] black_start:21.0 black_end:21.30 black_duration:0.30")
        self.assertEqual(analyzer.abort_issue_count, 2)
        self.assertTrue(analyzer.should_abort())

    def test_idet_and_yavg_stats_stream_incrementally(self):
        analyzer = mc.FFmpegStreamAnalyzer()
        analyzer.feed_line("stdout", "lavfi.signalstats.YAVG=10.5")
        analyzer.feed_line("stdout", "lavfi.signalstats.YAVG=210.25")
        analyzer.feed_line("stdout", "lavfi.idet.single.progressive=12")
        analyzer.feed_line("stdout", "lavfi.idet.single.tff=100")
        analyzer.feed_line("stdout", "lavfi.idet.single.bff=50")
        self.assertEqual(analyzer.yavg_count, 2)
        self.assertAlmostEqual(analyzer.yavg_min, 10.5)
        self.assertAlmostEqual(analyzer.yavg_max, 210.25)
        self.assertEqual(analyzer.progressive_count, 12)
        self.assertEqual(analyzer.tff_count, 100)
        self.assertEqual(analyzer.bff_count, 50)

    def test_idet_stderr_summary_line_parsed_without_metadata_print(self):
        analyzer = mc.FFmpegStreamAnalyzer()
        analyzer.feed_line(
            "stderr",
            "[Parsed_idet_1 @ 0x7fa6fa104380] Single frame detection: TFF:    12 BFF:     8 Progressive:    60 Undetermined:     0",
        )
        self.assertTrue(analyzer.has_tff)
        self.assertTrue(analyzer.has_bff)
        self.assertEqual(analyzer.tff_count, 12)
        self.assertEqual(analyzer.bff_count, 8)
        self.assertEqual(analyzer.progressive_count, 60)

    def test_progress_callback_emits_percent_and_speed(self):
        events = []
        analyzer = mc.FFmpegStreamAnalyzer(
            total_duration_seconds=300.0,
            progress_callback=events.append,
        )
        analyzer.feed_line(
            "stderr",
            "frame=  900 fps=300 q=-0.0 size=N/A time=00:01:30.00 bitrate=N/A speed=12.5x",
        )
        self.assertEqual(len(events), 1)
        ev = events[0]
        self.assertEqual(ev["stage"], "scan")
        self.assertAlmostEqual(ev["current_seconds"], 90.0, places=2)
        self.assertAlmostEqual(ev["percent"], 30.0, places=1)
        self.assertAlmostEqual(ev["speed_x"], 12.5, places=2)
        self.assertAlmostEqual(ev["fps"], 300.0, places=1)


class TestMediaInfoAndFilters(unittest.TestCase):
    def test_filter_chain_places_idet_before_scale(self):
        with mock.patch.object(mc.MediaChecker, "_check_ffmpeg"):
            for profile in ("fast", "balanced"):
                checker = mc.MediaChecker(scan_profile=profile)
                chain = checker._get_filter_chain()
                self.assertIn("idet", chain)
                self.assertIn("scale=", chain)
                self.assertLess(chain.index("idet"), chain.index("scale="))

    def test_get_media_info_handles_na_and_attached_pic(self):
        probe_payload = {
            "format": {"duration": "N/A", "bit_rate": "N/A"},
            "streams": [
                {
                    "codec_type": "video",
                    "codec_name": "mjpeg",
                    "width": 500,
                    "height": 500,
                    "r_frame_rate": "90000/1",
                    "disposition": {"attached_pic": 1},
                },
                {
                    "codec_type": "video",
                    "codec_name": "prores",
                    "width": 3840,
                    "height": 2160,
                    "r_frame_rate": "24000/1001",
                    "disposition": {"attached_pic": 0},
                },
                {
                    "codec_type": "audio",
                    "codec_name": "pcm_s24le",
                },
                {
                    "codec_type": "audio",
                    "codec_name": "aac",
                },
            ],
        }
        with mock.patch.object(mc.MediaChecker, "_check_ffmpeg"):
            checker = mc.MediaChecker()
            with mock.patch.object(
                checker,
                "_run_ffmpeg_interruptible",
                return_value=(True, json.dumps(probe_payload), "", False),
            ):
                info = checker.get_media_info("/tmp/fake.mov")
        self.assertTrue(info["probe_success"])
        self.assertEqual(info["duration"], 0.0)
        self.assertEqual(info["bit_rate"], 0)
        self.assertEqual(info["video_codec"], "prores")
        self.assertEqual(info["width"], 3840)
        self.assertEqual(info["height"], 2160)
        self.assertAlmostEqual(info["fps"], 24000 / 1001, places=3)
        self.assertEqual(info["audio_codec"], "pcm_s24le")

    def test_cancelled_check_video_never_passes(self):
        with mock.patch.object(mc.MediaChecker, "_check_ffmpeg"):
            checker = mc.MediaChecker()
            stop_evt = threading.Event()
            stop_evt.set()
            result = checker.check_video("/tmp/fake.mov", stop_event=stop_evt)
        self.assertTrue(result["cancelled"])
        self.assertFalse(result["passed"])
        self.assertIn("检测被中断", result["issues"])

    def test_tearing_message_reports_interlaced_frames_instead_of_zero(self):
        with mock.patch.object(mc.MediaChecker, "_check_ffmpeg"):
            checker = mc.MediaChecker(scan_profile="fast")
            fake_info = {
                "duration": 60.0,
                "bit_rate": 5000000,
                "video_codec": "h264",
                "audio_codec": "aac",
                "width": 1920,
                "height": 1080,
                "fps": 25.0,
                "error": None,
                "cancelled": False,
                "probe_success": True,
                "probe_timeout_seconds": 120,
                "probe_command": ["ffprobe"],
                "probe_command_display": "ffprobe",
            }

            def fake_stream(cmd, stop_event, timeout, analyzer, abort_signal):
                analyzer.feed_line("stdout", "lavfi.idet.single.progressive=5")
                analyzer.feed_line("stdout", "lavfi.idet.single.tff=70")
                analyzer.feed_line("stdout", "lavfi.idet.single.bff=10")
                return True, "", False, False

            with mock.patch.object(checker, "get_media_info", return_value=fake_info):
                with mock.patch.object(checker, "_run_streaming_ffmpeg", side_effect=fake_stream):
                    result = checker.check_video("/tmp/interlaced.mov")

        self.assertFalse(result["passed"])
        self.assertTrue(any("交错帧 80" in issue for issue in result["issues"]))
        self.assertFalse(any("异常帧 0 个" in issue for issue in result["issues"]))


class TestFileCollectionAndInstaller(unittest.TestCase):
    def test_collect_video_files_skips_hidden_and_nas_dirs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "A001.mov").write_bytes(b"0")
            (root / "._A001.mov").write_bytes(b"0")
            (root / ".hidden.mp4").write_bytes(b"0")
            (root / "notes.txt").write_text("hi", encoding="utf-8")

            sub = root / "Day1"
            sub.mkdir()
            (sub / "B001.mxf").write_bytes(b"0")

            nas = root / "@eaDir"
            nas.mkdir()
            (nas / "proxy.mp4").write_bytes(b"0")

            dotdir = root / ".Trashes"
            dotdir.mkdir()
            (dotdir / "deleted.mov").write_bytes(b"0")

            found_rec = mc.collect_video_files(str(root), recursive=True)
            names_rec = sorted(Path(p).name for p in found_rec)
            self.assertEqual(names_rec, ["A001.mov", "B001.mxf"])

            found_flat = mc.collect_video_files(str(root), recursive=False)
            names_flat = sorted(Path(p).name for p in found_flat)
            self.assertEqual(names_flat, ["A001.mov"])

            found_single = mc.collect_video_files(str(root / "A001.mov"), recursive=False)
            self.assertEqual(found_single, [str(root / "A001.mov")])

    def test_ffmpeg_installer_streams_zip_and_avoids_path_duplication(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            ffprobe_zip = tmp_path / "ffprobe.zip"
            with zipfile.ZipFile(ffprobe_zip, "w") as zf:
                zf.writestr("nested/ffprobe", b"#!/bin/sh\necho ok\n")

            target_dir = tmp_path / "cache_ffmpeg"
            old_path = os.environ.get("PATH", "")
            try:
                ok1 = mc_ui.FFmpegInstaller.install_static_ffmpeg_from_local(
                    str(ffprobe_zip), target_dir=target_dir
                )
                ok2 = mc_ui.FFmpegInstaller.install_static_ffmpeg_from_local(
                    str(ffprobe_zip), target_dir=target_dir
                )
                self.assertTrue(ok1)
                self.assertTrue(ok2)
                self.assertTrue((target_dir / "ffprobe").is_file())
                # Ensure target_dir is only prepended once
                parts = os.environ.get("PATH", "").split(os.pathsep)
                self.assertEqual(parts.count(str(target_dir)), 1)
            finally:
                os.environ["PATH"] = old_path

    def test_atomic_write_json_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "nested" / "state.json"
            payload = {"records": {"a.mov": {"review_status": "通过"}}, "count": 1}
            mc_ui.atomic_write_json(target, payload)
            self.assertTrue(target.is_file())
            with open(target, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            self.assertEqual(loaded, payload)

    def test_extract_result_file_snapshot_no_attribute_error(self):
        # Regression test: previously called missing self._build_file_state
        dummy = mc_ui.MediaCheckerGUI.__new__(mc_ui.MediaCheckerGUI)
        with tempfile.TemporaryDirectory() as tmp:
            clip = Path(tmp) / "clip.mp4"
            clip.write_bytes(b"12345")
            snap = dummy._extract_result_file_snapshot({"file": str(clip), "details": {}})
            self.assertEqual(snap.get("size_bytes"), 5)
            self.assertIn("modified_at", snap)

            # Missing file should return {} instead of None or raising AttributeError
            missing_snap = dummy._extract_result_file_snapshot({"file": str(Path(tmp) / "none.mp4"), "details": {}})
            self.assertEqual(missing_snap, {})

    def test_native_drop_class_and_handlers(self):
        if sys.platform == "darwin":
            cls = drop_target._build_class()
            self.assertIsNotNone(cls)

        class _DummyVar:
            def __init__(self):
                self.value = ""

            def set(self, v):
                self.value = v

        dummy = mc_ui.MediaCheckerGUI.__new__(mc_ui.MediaCheckerGUI)
        dummy.is_scanning = False
        dummy.is_monitoring = False
        dummy.scan_path = _DummyVar()
        dummy.monitor_path = _DummyVar()
        dummy._log = lambda *_a, **_kw: None
        dummy._log_monitor = lambda *_a, **_kw: None

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            clip = tmp_dir / "A001.mov"
            clip.write_bytes(b"0")

            # Manual mode accepts both folders and single files
            dummy._apply_dropped_manual_paths((str(tmp_dir),))
            self.assertEqual(dummy.scan_path.value, str(tmp_dir))
            dummy._apply_dropped_manual_paths((str(clip),))
            self.assertEqual(dummy.scan_path.value, str(clip))

            # Monitor mode resolves a dropped file to its parent directory
            dummy._apply_dropped_monitor_paths((str(clip),))
            self.assertEqual(dummy.monitor_path.value, str(tmp_dir))


class TestVideoEnhancementsAndAudioEngine(unittest.TestCase):
    def test_hard_error_keywords_without_false_positives(self):
        analyzer = mc.FFmpegStreamAnalyzer(issue_stop_threshold=10, input_path="/tmp/a.mov")
        analyzer.feed_line("stderr", "frame=  100 fps=50 time=00:00:10.00 bitrate=N/A")
        analyzer.feed_line("stderr", "[mov,mp4 @ 0x1] moov atom not found")
        analyzer.feed_line("stderr", "[h264 @ 0x1] Invalid NAL unit size")
        analyzer.feed_line("stderr", "[mov @ 0x1] stream 0, unexpected EOF")
        self.assertIn("封装头缺失", analyzer.decoding_error_types)
        self.assertIn("码流损坏", analyzer.decoding_error_types)
        self.assertIn("文件截断", analyzer.decoding_error_types)
        self.assertIn("00:00:10.00", analyzer.corrupted_timecodes)

        # Benign DTS warning must NOT trigger false positive
        clean = mc.FFmpegStreamAnalyzer(issue_stop_threshold=10, input_path="/tmp/b.mov")
        clean.feed_line("stderr", "Non-monotonous DTS in output stream 0:0")
        self.assertEqual(clean.decoding_error_types, set())

    def test_video_silent_early_eof_truncation_detected(self):
        with mock.patch.object(mc.MediaChecker, "_check_ffmpeg"):
            checker = mc.MediaChecker(scan_profile="fast", max_scan_minutes=5)
            fake_info = {
                "duration": 180.0,
                "bit_rate": 10000000,
                "video_codec": "h264",
                "audio_codec": "aac",
                "width": 1920,
                "height": 1080,
                "fps": 25.0,
                "error": None,
                "cancelled": False,
                "probe_success": True,
                "probe_timeout_seconds": 120,
                "probe_command": ["ffprobe"],
                "probe_command_display": "ffprobe",
            }

            def fake_early_eof(cmd, stop_event, timeout, analyzer, abort_signal):
                analyzer.feed_line("stderr", "frame= 2000 fps=100 time=00:01:20.00 bitrate=N/A")
                return True, "", False, False

            with mock.patch.object(checker, "get_media_info", return_value=fake_info):
                with mock.patch.object(checker, "_run_streaming_ffmpeg", side_effect=fake_early_eof):
                    res = checker.check_video("/tmp/truncated.mp4")

            self.assertFalse(res["passed"])
            self.assertTrue(res["details"]["truncation_check"]["early_eof"])
            self.assertTrue(any("截断" in issue for issue in res["issues"]))
            self.assertEqual(res["details"]["timecodes_summary"]["truncation"], "00:01:20.000")

            # Complete decode within tolerance passes
            def fake_complete(cmd, stop_event, timeout, analyzer, abort_signal):
                analyzer.feed_line("stderr", "frame= 4480 fps=100 time=00:02:59.20 bitrate=N/A")
                return True, "", False, False

            with mock.patch.object(checker, "get_media_info", return_value=fake_info):
                with mock.patch.object(checker, "_run_streaming_ffmpeg", side_effect=fake_complete):
                    res_ok = checker.check_video("/tmp/good.mp4")

            self.assertTrue(res_ok["passed"])
            self.assertFalse(res_ok["details"]["truncation_check"]["early_eof"])

    def test_inspect_wav_header_valid_and_truncated(self):
        import struct

        def make_wav_bytes(data_bytes: bytes, declared_data_size: int | None = None) -> bytes:
            decl = len(data_bytes) if declared_data_size is None else declared_data_size
            fmt_chunk = struct.pack('<4sIHHIIHH', b'fmt ', 16, 1, 2, 48000, 48000 * 4, 4, 16)
            data_chunk = struct.pack('<4sI', b'data', decl) + data_bytes
            riff_size = 4 + len(fmt_chunk) + 8 + decl
            return struct.pack('<4sI4s', b'RIFF', riff_size, b'WAVE') + fmt_chunk + data_chunk

        with tempfile.TemporaryDirectory() as tmp:
            good = Path(tmp) / "good.wav"
            good.write_bytes(make_wav_bytes(b'\x01\x00' * 4800))
            hdr_ok = mc.inspect_wav_header(str(good))
            self.assertTrue(hdr_ok["is_wav"])
            self.assertTrue(hdr_ok["valid"])
            self.assertEqual(hdr_ok["channels"], 2)
            self.assertEqual(hdr_ok["sample_rate"], 48000)

            trunc = Path(tmp) / "trunc.wav"
            trunc.write_bytes(make_wav_bytes(b'\x01\x00' * 1000, declared_data_size=48000 * 4 * 5))
            hdr_trunc = mc.inspect_wav_header(str(trunc))
            self.assertFalse(hdr_trunc["valid"])
            self.assertGreater(hdr_trunc["missing_bytes"], 100000)
            self.assertTrue(any("截断" in msg for msg in hdr_trunc["issues"]))

            zero_data = Path(tmp) / "unfinalized.wav"
            zero_data.write_bytes(make_wav_bytes(b'', declared_data_size=0))
            hdr_zero = mc.inspect_wav_header(str(zero_data))
            self.assertFalse(hdr_zero["valid"])
            self.assertTrue(any("大小为 0" in msg for msg in hdr_zero["issues"]))

    def test_audio_pcm_analyzer_empty_tracks_ignored_and_sync_dropout_caught(self):
        import array

        sr = 48000
        ch = 4
        # 2 seconds: ch 1 & 2 have quiet noise floor, ch 3 & 4 are completely empty unused tracks
        # Inject a 60ms simultaneous digital-zero dropout on ch 1 & 2 at t=1.00s..1.06s
        total_frames = sr * 2
        samples = array.array('i', [0] * (total_frames * ch))
        drop_start = sr
        drop_end = sr + int(sr * 0.060)
        for f in range(total_frames):
            if drop_start <= f < drop_end:
                continue
            val = 1200 if (f & 1) else -1200  # quiet ~-100dB real noise floor
            samples[f * ch + 0] = val
            samples[f * ch + 1] = -val
            # ch 2 & 3 stay 0 forever (unused tracks)

        analyzer = mc.AudioPCMAnalyzer(sample_rate=sr, channels=ch, min_dropout_ms=20, detect_glitch=True)
        analyzer.feed_bytes(samples.tobytes())
        summary = analyzer.finalize()

        self.assertEqual(summary["active_channels"], [1, 2])
        self.assertEqual(summary["empty_channels"], [3, 4])
        self.assertFalse(summary["all_channels_zero"])
        self.assertEqual(len(summary["dropouts"]), 1)
        d0 = summary["dropouts"][0]
        self.assertEqual(d0["channels"], [1, 2])
        self.assertTrue(d0["multi_track_sync"])
        self.assertTrue(d0["all_active_sync"])
        self.assertAlmostEqual(d0["start"], 1.0, delta=0.015)
        self.assertAlmostEqual(d0["duration"], 0.060, delta=0.015)
        self.assertEqual(summary["glitches"], [])

    def test_audio_pcm_analyzer_all_zero_and_corrupt_glitch_burst(self):
        import array

        sr = 48000
        # 1) All channels completely zero
        a_zero = mc.AudioPCMAnalyzer(sample_rate=sr, channels=2, min_dropout_ms=20)
        a_zero.feed_bytes(b'\x00' * (sr * 2 * 4))
        s_zero = a_zero.finalize()
        self.assertTrue(s_zero["all_channels_zero"])

        # 2) Corrupt rail-to-rail alternating burst at t=0.5s
        samples = array.array('i', [5000 if (i & 1) else -5000 for i in range(sr)])
        burst_pos = sr // 2
        for k in range(20):
            samples[burst_pos + k] = 2_000_000_000 if (k & 1) else -2_000_000_000
        a_glitch = mc.AudioPCMAnalyzer(sample_rate=sr, channels=1, min_dropout_ms=20, detect_glitch=True)
        a_glitch.feed_bytes(samples.tobytes())
        s_glitch = a_glitch.finalize()
        self.assertEqual(len(s_glitch["glitches"]), 1)
        self.assertAlmostEqual(s_glitch["glitches"][0]["start"], 0.5, delta=0.02)

        # Disabled glitch detection ignores it
        a_noglitch = mc.AudioPCMAnalyzer(sample_rate=sr, channels=1, min_dropout_ms=20, detect_glitch=False)
        a_noglitch.feed_bytes(samples.tobytes())
        self.assertEqual(a_noglitch.finalize()["glitches"], [])

    def test_collect_audio_files_and_iina_seek_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "T001.WAV").write_bytes(b"0")
            (root / "._T001.WAV").write_bytes(b"0")
            (root / "clip.mp4").write_bytes(b"0")
            sub = root / "Roll1"
            sub.mkdir()
            (sub / "T002.bwf").write_bytes(b"0")
            nas = root / "@eaDir"
            nas.mkdir()
            (nas / "ignore.wav").write_bytes(b"0")

            found = mc.collect_audio_files(str(root), recursive=True, wav_only=True)
            self.assertEqual(sorted(Path(p).name for p in found), ["T001.WAV", "T002.bwf"])

            # Fake IINA.app layout with iina-cli
            fake_iina = root / "IINA.app"
            macos_dir = fake_iina / "Contents" / "MacOS"
            macos_dir.mkdir(parents=True)
            (macos_dir / "IINA").write_bytes(b"bin")
            cli = macos_dir / "iina-cli"
            cli.write_bytes(b"cli")
            os.chmod(cli, 0o755)

            cmd, use_popen = mc_ui.IINAPlayerManager.build_launch_command(
                "/tmp/test.wav", fake_iina, start_seconds=12.5
            )
            self.assertTrue(use_popen)
            self.assertEqual(cmd, [str(cli), "--no-stdin", "--mpv-start=12.50", "/tmp/test.wav"])

            # Verify -2s lead-in calculation
            fake_res = {
                "details": {
                    "audio_analysis": {
                        "dropouts": [{"channels": [1, 2], "start": 14.5, "duration": 0.1, "start_tc": "00:00:14.500", "multi_track_sync": True}],
                        "glitches": [],
                    }
                }
            }
            self.assertAlmostEqual(mc_ui.MediaCheckerGUI._compute_seek_start_seconds(fake_res), 12.5, places=2)
            self.assertEqual(mc_ui.MediaCheckerGUI._compute_seek_start_seconds(fake_res, target_seconds=1.0), 0.0)


if __name__ == "__main__":
    unittest.main()
