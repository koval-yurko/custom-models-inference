import threading
import time
import unittest

from whisper_engine.priority import Hooked, LiveFirst, paced


class LiveFirstTest(unittest.TestCase):
    def test_wait_returns_at_once_without_live_decode(self):
        gate = LiveFirst()
        start = time.monotonic()
        gate.wait()
        self.assertLess(time.monotonic() - start, 0.05)

    def test_wait_blocks_while_a_live_decode_runs(self):
        gate = LiveFirst()
        done = threading.Event()
        with gate.live():
            t = threading.Thread(target=lambda: (gate.wait(), done.set()))
            t.start()
            self.assertFalse(done.wait(0.1))  # the file step waits
        self.assertTrue(done.wait(1))  # and continues after the live decode ends
        t.join()

    def test_wait_blocks_until_all_live_decodes_end(self):
        gate = LiveFirst()
        done = threading.Event()
        with gate.live():
            with gate.live():
                t = threading.Thread(target=lambda: (gate.wait(), done.set()))
                t.start()
            self.assertFalse(done.wait(0.1))  # 1 live decode still runs
        self.assertTrue(done.wait(1))
        t.join()

    def test_live_counter_drops_after_an_error(self):
        gate = LiveFirst()
        with self.assertRaises(RuntimeError):
            with gate.live():
                raise RuntimeError("decode failed")
        start = time.monotonic()
        gate.wait()
        self.assertLess(time.monotonic() - start, 0.05)


class PacedTest(unittest.TestCase):
    def test_waits_before_each_item(self):
        log = []

        class Gate:
            def wait(self):
                log.append("wait")

        def items():
            for i in range(2):
                log.append(i)
                yield i

        self.assertEqual(list(paced(items(), Gate())), [0, 1])
        self.assertEqual(log, ["wait", 0, "wait", 1, "wait"])


class HookedTest(unittest.TestCase):
    def test_passes_the_hook_and_the_arguments(self):
        calls = []

        class Pipeline:
            _embedding = "emb"

            def __call__(self, file, **kw):
                kw["hook"]("segmentation", None, total=2, completed=1)
                return file, kw

        hook = lambda *a, **k: calls.append((a, k))
        out = Hooked(Pipeline(), hook)({"waveform": 1}, num_speakers=2)
        self.assertEqual(out[0], {"waveform": 1})
        self.assertEqual(out[1]["num_speakers"], 2)
        self.assertEqual(calls, [(("segmentation", None), {"total": 2, "completed": 1})])

    def test_other_attributes_come_from_the_pipeline(self):
        class Pipeline:
            _embedding = "emb"

        self.assertEqual(Hooked(Pipeline(), None)._embedding, "emb")


if __name__ == "__main__":
    unittest.main()
