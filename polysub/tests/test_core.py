"""核心單元測試（Phase 2）：只用標準函式庫，`python -m unittest discover -s tests`。"""
from __future__ import annotations

import ast
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.config import SRC, Settings  # noqa: E402
from app.core.cache import Cache, video_id  # noqa: E402
from app.core.coverage import IntervalSet  # noqa: E402
from app.core.export import to_ass, to_bilingual_ass, to_srt, to_vtt  # noqa: E402
from app.core.lang_lock import LangLock  # noqa: E402
from app.core.line_builder import build_lines, is_speech_text, join_words, wrap  # noqa: E402
from app.core.orchestrator import Orchestrator  # noqa: E402
from app.core.scheduler import P0, P1, P3, Job, Scheduler  # noqa: E402
from app.core.translator import BatchItem, build_prompt, parse_output, translate_batch  # noqa
from app.core.util import BufferPolicy  # noqa: E402
from app.engines.fake import FakeAsr, FakeMt  # noqa: E402
from workers.common import commit_segments, merge_vad  # noqa: E402


def words(text, start, per=0.2):
    out, t = [], start
    for ch in text:
        out.append({"w": ch, "s": t, "e": t + per})
        t += per
    return out


class TestIntervals(unittest.TestCase):
    def test_merge_and_gaps(self):
        s = IntervalSet()
        s.add(0, 10)
        s.add(20, 30)
        s.add(9, 21)
        self.assertEqual(s.intervals(), [(0, 30)])
        s.add(40, 50)
        self.assertEqual(s.gaps(0, 60), [(30, 40), (50, 60)])
        self.assertEqual(s.covered_until(5), 30)
        self.assertEqual(s.covered_until(35), 35)
        self.assertAlmostEqual(s.total(), 40)
        self.assertAlmostEqual(s.total(25, 45), 10)

    def test_adjacent_join(self):
        s = IntervalSet([(0, 10), (10.02, 20)])
        self.assertEqual(len(s), 1)

    def test_remove_and_minus(self):
        s = IntervalSet([(0, 100)])
        s.remove(10, 20)
        self.assertEqual(s.intervals(), [(0, 10), (20, 100)])
        m = IntervalSet([(0, 50), (60, 100)]).minus([(5, 8), (45, 65), (90, 200)])
        self.assertEqual(m.intervals(), [(0, 5), (8, 45), (65, 90)])

    def test_covered_until_tolerance(self):
        s = IntervalSet([(0, 10), (10.2, 20)], join=0.0)
        self.assertEqual(s.covered_until(1), 10)
        self.assertEqual(s.covered_until(1, tol=0.3), 20)


class TestCommitRule(unittest.TestCase):
    def test_sentence_not_cut(self):
        segs = [{"start": 2, "end": 6, "text": "a"}, {"start": 27, "end": 33, "text": "b"},
                {"start": 31, "end": 34, "text": "c"}]
        c, until, eof = commit_segments(segs, 0, 30, 35)
        self.assertEqual([x["text"] for x in c], ["a", "b"])   # 開始 < t1 才提交
        self.assertEqual(until, 33)                            # 下一窗從句子結束處開始
        self.assertFalse(eof)

    def test_silence_window(self):
        c, until, _ = commit_segments([], 0, 30, 35)
        self.assertEqual((c, until), ([], 30))

    def test_eof(self):
        segs = [{"start": 58, "end": 59.5, "text": "z"}]
        c, until, eof = commit_segments(segs, 30, 55, 60, duration=60)
        self.assertTrue(eof)
        self.assertEqual(len(c), 1)
        self.assertEqual(until, 60)

    def test_vad_merge(self):
        spans = [(0, 1), (1.5, 2.0), (2.3, 6), (10, 11), (30, 70)]
        out = merge_vad(spans, merge_to=4, max_seg=30)
        self.assertEqual(out[0], (0, 6))              # 短段合併到 ≥ 4 秒
        self.assertTrue(all(b - a <= 30 + 1e-9 for a, b in out))


class TestLineBuilder(unittest.TestCase):
    def test_sentence_punct_break(self):
        segs = [{"start": 0, "end": 5, "text": "こんにちは。元気ですか？",
                 "words": words("こんにちは。元気ですか？", 0)}]
        lines = build_lines(segs)
        self.assertEqual([l.text for l in lines], ["こんにちは。", "元気ですか？"])

    def test_pause_break(self):
        w = words("あいう", 0) + words("えお", 3.0)
        lines = build_lines([{"start": 0, "end": 4, "text": "あいうえお", "words": w}])
        self.assertEqual([l.text for l in lines], ["あいう", "えお"])

    def test_length_and_duration_limit(self):
        text = "あ" * 60
        lines = build_lines([{"start": 0, "end": 6, "text": text, "words": words(text, 0, 0.09)}])
        self.assertTrue(all(len(l.text) <= 44 for l in lines))
        text = "い" * 40
        lines = build_lines([{"start": 0, "end": 12, "text": text,
                              "words": words(text, 0, 0.3)}])
        self.assertTrue(all(l.words[-1]["e"] - l.words[0]["s"] <= 6.0 + 1e-6 for l in lines))

    def test_end_time_rules(self):
        segs = [{"start": 0, "end": 0.4, "text": "あ", "words": words("あ", 0, 0.2)},
                {"start": 5, "end": 6, "text": "はい", "words": words("はい", 5)}]
        l1, l2 = build_lines(segs)
        self.assertAlmostEqual(l1.end, 1.0)          # 最短顯示 1 秒
        self.assertAlmostEqual(l2.end, 5.4 + 0.6)    # 最後一個詞 + 0.6

    def test_end_clipped_by_next(self):
        segs = [{"start": 0, "end": 1, "text": "あ。", "words": words("あ。", 0)},
                {"start": 0.6, "end": 2, "text": "い", "words": words("い", 0.6)}]
        l1, l2 = build_lines(segs)
        self.assertLessEqual(l1.end, l2.start)

    def test_latin_join_and_wrap(self):
        self.assertEqual(join_words([" Hello", " world", "!"]), "Hello world!")
        self.assertEqual(join_words(["Hello", "world", ","]), "Hello world,")
        self.assertEqual(join_words(["안녕", "하세요"]), "안녕 하세요")
        rows = wrap("word " * 20)
        self.assertLessEqual(len(rows), 2)

    def test_speech_filter(self):
        self.assertFalse(is_speech_text("……"))
        self.assertFalse(is_speech_text("/////"))
        self.assertFalse(is_speech_text("ああああああ"))
        self.assertTrue(is_speech_text("うん"))       # 06 #6：短語氣詞不能被丟掉
        self.assertTrue(is_speech_text("あ"))


class TestLangLock(unittest.TestCase):
    def test_lock_after_8_segments(self):
        ll = LangLock()
        segs = [{"start": 0, "end": 5}]
        locked = [ll.observe("ja", 0.95, segs) for _ in range(8)]
        self.assertEqual(locked, [False] * 7 + [True])
        self.assertEqual(ll.request_language, "ja")

    def test_short_segments_ignored_and_mixed(self):
        ll = LangLock()
        for _ in range(20):
            ll.observe("ja", 0.9, [{"start": 0, "end": 2}])     # < 4 秒不投票
        self.assertIsNone(ll.locked)
        for i in range(10):
            ll.observe("ja" if i % 2 else "ko", 0.9, [{"start": 0, "end": 6}])
        self.assertIsNone(ll.locked)                             # 未達 80% 不鎖定

    def test_fallback(self):
        ll = LangLock()
        ll.set_manual("th")
        self.assertTrue(ll.use_fallback_asr)


class TestTranslator(unittest.TestCase):
    def test_prompt_format(self):
        p = build_prompt(["こんにちは", "さようなら"], "zh-Hant", [("京都", "京都")],
                         [("やあ", "嗨")])
        self.assertIn("參考下面的術語對照：\n京都 → 京都", p)
        self.assertIn("やあ ||| 嗨", p)
        self.assertIn("翻譯成繁體中文", p)
        self.assertIn("使用台灣用語", p)
        self.assertTrue(p.endswith("[1] こんにちは\n[2] さようなら"))
        self.assertNotIn("術語", build_prompt(["a"], "en"))

    def test_parse(self):
        self.assertEqual(parse_output("[1] 「你好」\n\n[2] 再見 ", 2), ["你好", "再見"])
        self.assertIsNone(parse_output("[1] a\n[1] b", 2))
        self.assertIsNone(parse_output("[1] a\n[3] b", 2))
        self.assertIsNone(parse_output("[1] a", 2))

    def test_split_half_retry(self):
        class Flaky:
            def __init__(self):
                self.calls = []

            def complete(self, prompt, max_tokens):
                import re
                rows = re.findall(r"^\[(\d+)\] (.*)$", prompt, re.M)
                self.calls.append(len(rows))
                if len(rows) > 2:
                    return "\n".join(f"[{i}] x" for i, _ in rows[:-1])   # 漏最後一行
                if any("BAD" in t for _, t in rows):
                    return "garbage"
                return "\n".join(f"[{i}] T:{t}" for i, t in rows)

        eng = Flaky()
        items = [BatchItem(i, f"s{i}") for i in range(8)] + [BatchItem(99, "BAD")]
        r = translate_batch(eng, items, "en")
        self.assertEqual(len(r), 9)
        self.assertEqual(r[0], ("T:s0", "ok"))
        self.assertEqual(r[99], ("BAD", "failed"))   # 拆到 1 行還失敗 → 保留原文
        self.assertEqual(eng.calls[0], 9)


class TestScheduler(unittest.TestCase):
    def test_priority_order_and_dedupe(self):
        sc = Scheduler()
        sc.set_pending([Job("asr", "v", P3, 10, t0=10), Job("mt", "v", P0, 50, lang="en",
                                                            line_ids=(1,)),
                        Job("asr", "v", P0, 30, t0=30), Job("asr", "v", P1, 5, t0=30)])
        order = [(j.priority, j.t) for j in sc.pending()]
        self.assertEqual(order, [(P0, 30), (P0, 50), (P3, 10)])
        j = sc.pop()
        self.assertIs(sc.running, j)
        sc.set_pending([Job("asr", "v", P0, 30, t0=30)])      # 執行中的工作不重複排
        self.assertEqual(sc.pending(), [])

    def test_buffer_hysteresis(self):
        b = BufferPolicy(wait=True, pause_below=1, resume_at=5)
        self.assertFalse(b.update(10))
        self.assertTrue(b.update(0.5))
        self.assertTrue(b.update(3))      # 還沒到 5 秒，繼續等
        self.assertFalse(b.update(5))
        self.assertFalse(BufferPolicy(wait=False).update(0))


class OrchBase(unittest.TestCase):
    DURATION = 600.0

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="polysub_test_"))
        d = self.tmp / "samples" / "_ui_test"
        d.mkdir(parents=True)
        self.video = d / "testsrc.mkv"
        self.video.write_bytes(os.urandom(300_000))
        self.cache = Cache(self.tmp / "cache.db")
        self.st = Settings(default_main="zh-Hant", default_sub=SRC)
        self.asr = FakeAsr(self.DURATION)
        self.mt = FakeMt(error_rate=0.0)
        self.orch = Orchestrator(self.cache, self.st, self.asr, self.mt)

    def tearDown(self):
        self.cache.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def drain(self, limit=5000):
        n = 0
        while self.orch.run_one() and n < limit:
            n += 1
        return n


class TestOrchestrator(OrchBase):
    def test_first_job_is_p0_asr_at_playhead(self):
        self.orch.open(str(self.video), self.DURATION)
        j = self.orch.next_job()
        self.assertEqual((j.kind, j.priority, j.t0), ("asr", P0, 0.0))

    def test_full_run_and_reopen_from_cache(self):
        self.orch.open(str(self.video), self.DURATION)
        self.orch.add_language("en")
        self.drain()
        s = self.orch.active
        self.assertGreater(len(s.lines), 50)
        self.assertAlmostEqual(s.progress(SRC), 1.0, places=2)
        self.assertAlmostEqual(s.progress("zh-Hant"), 1.0, places=2)
        self.assertAlmostEqual(s.progress("en"), 1.0, places=2)
        # 時間上不重疊、句子不被切斷
        for a, b in zip(s.lines, s.lines[1:]):
            self.assertLessEqual(a.end, b.start + 1e-6)
        # 重開：從快取讀取，不需要再跑任何工作
        n_lines = len(s.lines)
        self.orch.flush_coverage()
        orch2 = Orchestrator(self.cache, self.st, FakeAsr(self.DURATION), FakeMt())
        s2 = orch2.open(str(self.video), self.DURATION)
        self.assertEqual(len(s2.lines), n_lines)
        self.assertIsNone(orch2.next_job())
        m, sub, ln = orch2.display(s2.lines[3].start + 0.01)
        self.assertTrue(m.startswith("〔繁〕"))
        self.assertEqual(sub, ln.text)

    def test_seek_prioritises_new_position_then_backfills(self):
        self.orch.open(str(self.video), self.DURATION)
        for _ in range(3):
            self.orch.run_one()
        self.orch.seek(400)
        j = self.orch.next_job()
        self.assertEqual((j.kind, j.priority), ("asr", P0))
        self.assertAlmostEqual(j.t0, 400.0)
        self.orch.scheduler.done(j)
        self.orch.scheduler.running = None
        self.drain()
        s = self.orch.active
        self.assertAlmostEqual(s.asr.total(0, self.DURATION), self.DURATION, delta=0.5)

    def test_fillers_rescued_after_lock(self):
        """06 #6：自動偵測漏掉的「うん」在語言鎖定後重跑救回。"""
        self.orch.open(str(self.video), self.DURATION)
        self.drain()
        s = self.orch.active
        self.assertEqual(s.lang.locked, "ja")
        fillers = [u for u in self.asr.script if u.text in ("うん", "あ", "ええ", "そう")]
        self.assertTrue(fillers)
        got = sum(1 for u in fillers if any(u.text in l.text and l.start - 0.01 <= u.start < l.end
                                            for l in s.lines))
        self.assertEqual(got, len(fillers))

    def test_manual_translation_not_overwritten(self):
        self.orch.open(str(self.video), self.DURATION)
        self.drain()
        s = self.orch.active
        lid = s.lines[5].id
        self.orch.set_manual_translation(lid, "zh-Hant", "人工譯文")
        self.orch.retranslate_matching(s.lines[5].text[:2], "zh-Hant")
        self.drain()
        self.assertEqual(self.orch.text_of(lid, "zh-Hant"), "人工譯文")
        self.assertEqual(self.cache.translations(s.vid, "zh-Hant")[lid], ("人工譯文", "manual"))

    def test_glossary_injected(self):
        prompts = []
        orig = self.mt.complete
        self.mt.complete = lambda p, m: (prompts.append(p), orig(p, m))[1]
        s = self.orch.open(str(self.video), self.DURATION)
        self.cache.set_glossary(s.vid, "橋", "zh-Hant", "橋樑")
        self.drain()
        self.assertTrue(any("橋 → 橋樑" in p for p in prompts))

    def test_role_uniqueness(self):
        self.orch.open(str(self.video), self.DURATION)
        self.orch.add_language("en")
        self.orch.set_role("en", "main")
        t = self.orch.active.tracks
        self.assertEqual(t["en"], "main")
        self.assertEqual(t["zh-Hant"], "hidden")
        self.assertEqual(sum(1 for r in t.values() if r == "main"), 1)

    def test_failure_requeue_then_skip_and_restart(self):
        restarts = []
        self.orch.restart_hook = restarts.append

        class Dead:
            model_name = "dead"

            def transcribe(self, *a, **k):
                raise TimeoutError("asr 逾時")
        self.orch.asr_engine = Dead()
        self.orch.open(str(self.video), self.DURATION)
        for _ in range(3):
            self.orch.run_one()
        self.assertEqual(restarts, ["asr"])          # 連續 3 次失敗 → 重啟子行程
        self.assertGreater(self.orch.active.asr.total(), 0)  # 同一窗失敗兩次 → 跳過，不卡住

    def test_background_video_lower_priority(self):
        other = self.video.parent / "testsrc2.mkv"
        other.write_bytes(os.urandom(200_000))
        self.orch.open(str(self.video), self.DURATION)
        self.orch.add_background(str(other), 300)
        jobs = self.orch.plan()
        bg = [j for j in jobs if j.video_id != self.orch.active.vid]
        self.assertTrue(bg)
        self.assertTrue(all(j.priority == 4 for j in bg))

    def test_search(self):
        self.orch.open(str(self.video), self.DURATION)
        self.drain()
        r = self.cache.search("百年前")
        self.assertTrue(r)
        self.assertTrue(self.cache.search("〔繁〕"))


class TestExport(unittest.TestCase):
    cues = [(1.0, 2.5, "第一句"), (3.0, 4.0, "second, line"), (61.2, 3661.5, "長")]

    def test_srt(self):
        s = to_srt(self.cues)
        self.assertTrue(s.startswith("1\n00:00:01,000 --> 00:00:02,500\n第一句\n"))
        self.assertIn("3\n00:01:01,200 --> 01:01:01,500\n長", s)

    def test_vtt(self):
        v = to_vtt(self.cues)
        self.assertTrue(v.startswith("WEBVTT\n"))
        self.assertIn("00:00:03.000 --> 00:00:04.000", v)

    def test_ass(self):
        a = to_ass([(0, 1, "a{b}\\c")])
        self.assertIn("Dialogue: 0,0:00:00.00,0:00:01.00,Main,,0,0,0,,a\\{b\\}\\\\c", a)
        b = to_bilingual_ass([(0, 1, "主")], [(0, 1, "副")])
        self.assertIn(",Main,", b)
        self.assertIn(",Sub,", b)
        self.assertIn("&H00A6E6F2", b)   # #F2E6A6 → BGR

    def test_video_id_stable(self):
        d = Path(tempfile.mkdtemp())
        try:
            p = d / "a.bin"
            p.write_bytes(os.urandom(3 << 20))
            q = d / "renamed.bin"
            shutil.copy(p, q)
            self.assertEqual(video_id(p), video_id(q))
        finally:
            shutil.rmtree(d, ignore_errors=True)


class TestRegressions(unittest.TestCase):
    def test_cache_migrates_old_schema(self):
        """既有 cache.db 的 lines 沒有 model 欄位時，要自動補上而不是寫入失敗。"""
        import sqlite3
        from app.core.line_builder import Line
        d = Path(tempfile.mkdtemp())
        try:
            db = d / "cache.db"
            c = sqlite3.connect(db)
            c.execute("CREATE TABLE lines (id INTEGER PRIMARY KEY AUTOINCREMENT, video_id TEXT NOT NULL,"
                      " start REAL NOT NULL, end REAL NOT NULL, src_text TEXT NOT NULL)")
            c.commit()
            c.close()
            cache = Cache(db)
            ids = cache.add_lines("v", [Line(0, 1, "あ")], "m")
            self.assertEqual(len(ids), 1)
            cache.close()
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_cohere_alignment_format(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("aw", ROOT / "workers" / "asr_worker.py")
        aw = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(aw)
        al = {"text": "この橋", "chunks": [{"text": "こ", "timestamp": (0.1, 0.3)},
                                          {"text": "の", "timestamp": (0.3, 0.5)}],
              "unaligned_words": [], "alignment_error": None}
        self.assertEqual(aw._norm_words(al), [{"w": "こ", "s": 0.1, "e": 0.3},
                                              {"w": "の", "s": 0.3, "e": 0.5}])
        self.assertEqual(aw._norm_words([{"word": "a", "start": 1, "end": 2}, "bad"]),
                         [{"w": "a", "s": 1.0, "e": 2.0}])

    def test_complete_error_counts_as_failure(self):
        """寫入結果時出錯：照失敗處理（重排一次後跳過），不能無限重試同一段。"""
        tmp = Path(tempfile.mkdtemp())
        try:
            v = tmp / "t.mkv"
            v.write_bytes(os.urandom(100_000))
            cache = Cache(tmp / "c.db")
            orch = Orchestrator(cache, Settings(), FakeAsr(120), FakeMt(error_rate=0))
            orch.open(str(v), 120)
            orch._complete_asr = lambda *a: (_ for _ in ()).throw(RuntimeError("db"))
            first = orch.run_one()
            orch.run_one()
            third = orch.run_one()
            self.assertNotEqual((first.t0, first.kind), (third.t0, third.kind))
            cache.close()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class TestProcessIsolation(unittest.TestCase):
    """硬性規則 1：UI 行程（app/）不准 import torch 或任何 CUDA 套件。"""
    BANNED = {"torch", "transformers", "torchaudio", "silero_vad", "qwen_asr", "llama_cpp",
              "cupy", "pycuda", "vllm"}

    def test_no_cuda_imports_in_app(self):
        for py in (ROOT / "app").rglob("*.py"):
            tree = ast.parse(py.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                names = []
                if isinstance(node, ast.Import):
                    names = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom) and node.module:
                    names = [node.module]
                for n in names:
                    self.assertNotIn(n.split(".")[0], self.BANNED, f"{py}: import {n}")


class TestSimulation(unittest.TestCase):
    def test_nonfunctional_requirements(self):
        from app.sim import simulate
        d = Path(tempfile.mkdtemp(prefix="polysub_sim_"))
        try:
            r = simulate(duration=1200, seek_at=300, seek_to=900, workdir=d, quiet=True)
            for k, ok in r["checks"].items():
                if k.startswith("3 條"):
                    continue          # 快轉縮短了播放時間，這項看無快轉的情境
                self.assertTrue(ok, k)
            r = simulate(duration=1200, seek_at=None, workdir=d / "b", quiet=True)
            self.assertTrue(all(r["checks"].values()), r["checks"])
        finally:
            shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
