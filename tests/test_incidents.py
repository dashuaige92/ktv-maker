import unittest
from incidents import reports


class Reports(unittest.TestCase):
    def test_publish_only_changes_and_safe_links(self):
        song = dict(id="abcdefghijk", title="Example", status="Failed", past=[], runs=[],
                    url="file:///sensitive", secret="never publish")
        data = dict(songs=[song])
        report = reports(data)
        self.assertNotIn("sensitive", str(report))
        self.assertNotIn("never publish", str(report))
        self.assertEqual(report, reports(data))
        song.update(status="Completed", past=["timing failed"])
        self.assertEqual(reports(data)["abcdefghijk"]["status"], "Completed")
        song["past"] = []
        self.assertFalse(reports(data))
