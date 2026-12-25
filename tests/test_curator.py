import unittest
from unittest.mock import Mock

from curator import curate
from discovery import encode, open_catalogue, snapshot

LEAD = dict(artist="架空楽団", category="franchise", score=80)


def hit(i):
    return dict(videoId=f"{i:011}", artists=[dict(name=LEAD["artist"])], title=f"架空曲 {i}")


def response(video):
    details = dict(videoId=video, title=hit(int(video))["title"], author="架空楽団 - Topic",
                   lengthSeconds="210", musicVideoType="MUSIC_VIDEO_TYPE_ATV", viewCount="9999")
    return dict(playabilityStatus=dict(status="OK"), videoDetails=details)


class CuratorTests(unittest.TestCase):
    def setUp(self):
        self.db = open_catalogue(":memory:")
        self.addCleanup(self.db.close)
        self.music = Mock()
        self.music.search.return_value = [hit(i) for i in range(8)]
        self.music.get_song.side_effect = response

    def run_batch(self, **kwargs):
        return curate(self.db, [LEAD], self.music, **kwargs)

    def test_budget_and_expansion(self):
        report = self.run_batch(budget=2)
        self.assertEqual(report["counts"]["calls"], 2)
        self.assertEqual(report["needed"]["franchise"], 299)
        self.assertLess(len(encode(report)), 500)
        self.assertEqual(self.run_batch()["counts"]["added"], 3)
        self.assertEqual(self.db.execute("SELECT count(*) FROM evidence").fetchone()[0], 4)

    def test_exact_and_refresh(self):
        lead = dict(LEAD, title=hit(2)["title"])
        curate(self.db, [lead], self.music)
        self.assertEqual(snapshot(self.db)["songs"][0]["score"], 74)
        curate(self.db, [lead], self.music)
        self.music.get_song.assert_called_once_with(hit(2)["videoId"])
        report = curate(self.db, [dict(lead, score=90)], self.music, refresh=True)
        self.assertEqual(report["counts"]["updated"], 1)
        self.assertEqual(snapshot(self.db)["songs"], [dict(lead, score=82,
            url="https://www.youtube.com/watch?v=00000000002")])

    def test_interruption(self):
        self.music.get_song.side_effect = [response(hit(0)["videoId"]), TimeoutError()]
        with self.assertRaises(TimeoutError):
            self.run_batch()
        self.assertEqual(len(snapshot(self.db)["songs"]), 1)
        self.music.get_song.side_effect = response
        self.run_batch(budget=2)
        self.music.get_song.assert_called_with(hit(1)["videoId"])
        self.assertEqual(len(snapshot(self.db)["songs"]), 2)

    def test_filter(self):
        self.db.execute("INSERT INTO history VALUES(?)", (hit(0)["videoId"],))
        self.music.search.return_value.extend([dict(hit(8), title="Track (Instrumental)"),
                                               dict(hit(9), artists=[dict(name="Other")])])
        def invalid(video):
            result = response(video)
            if int(video) == 1:
                result["playabilityStatus"]["status"] = "ERROR"
            else:
                key = ["title", "author", "lengthSeconds", "videoId", "musicVideoType",
                       "isLiveContent"][int(video)-2]
                result["videoDetails"][key] = "mismatch"
            return result
        self.music.get_song.side_effect = invalid
        self.assertEqual(self.run_batch()["counts"]["rejected"], 7)
        self.assertEqual(self.music.get_song.call_count, 7)
        self.assertFalse(snapshot(self.db)["songs"])

    def test_validate_before_search(self):
        for leads in ([LEAD]*21, [LEAD, dict(LEAD, score=True)], [dict(LEAD, title=" ")]):
            with self.assertRaises(ValueError):
                curate(self.db, leads, self.music)
        self.music.search.assert_not_called()

    def test_video_label_and_album_track(self):
        self.music.search.return_value = [hit(0)]
        self.run_batch()
        self.music.search.return_value = [
            dict(hit(1), title="架空楽団『架空曲 0』-MUSiC CLiP-"),
            dict(hit(2), title="架空楽団 – 架空曲 0 (Official Music Video)"),
            hit(3)]
        counts = self.run_batch()["counts"]
        self.assertEqual(counts["skipped"], 2)
        self.assertEqual(counts["added"], 1)

    def test_reject_truncated_versions_before_lookup(self):
        self.music.search.return_value = [
            dict(hit(i), title="架空曲 " + suffix)
            for i, suffix in enumerate(["ショートVer.", "YouTube EDIT ver.", "TVサイズ", "teaser"])]
        self.assertEqual(self.run_batch()["counts"]["added"], 0)
        self.music.get_song.assert_not_called()
