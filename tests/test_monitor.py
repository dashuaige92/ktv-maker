import unittest
from monitor import observe


class MonitorTests(unittest.TestCase):
    def test_retry_history(self):
        log = {}
        for t, msg in enumerate(["abcdefghijk: checking audio and lyrics", "abcdefghijk: extracting onscreen lyric timing",
                                 "Moved abcdefghijk to Failed: OCR did not find enough stable captions.",
                                 "abcdefghijk: checking audio and lyrics", "Track: rendering",
                                 "Keeping abcdefghijk in Queue until YouTube confirms processing"]):
            observe(log, t, "7", msg)
        first, second = log["runs"]["abcdefghijk"]
        self.assertEqual(first["outcome"], "Failed")
        self.assertEqual(second["stages"][-1], ["Render", 4])
        self.assertEqual(second["end"], 5)
        self.assertNotIn("current", log)

    def test_interrupted_process(self):
        log = {}
        observe(log, 1, "4", "abcdefghijk: checking audio and lyrics")
        observe(log, 2, "5", "Other: rendering")
        self.assertEqual(len(log["runs"]["abcdefghijk"][0]["stages"]), 1)
