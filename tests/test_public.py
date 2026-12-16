from unittest import TestCase
from public_status import public_song


class PublicStatus(TestCase):
    def test_allowlist(self):
        song = dict(id="abcdefghijk",title="Example",status="Failed",reason="internal",
                    fix="private",url="https://youtu.be/12345678901",runs=[dict(
                    stages=[["Alignment",23],["private",35]],end=39,detail="secret")])
        self.assertEqual(public_song(song),dict(id="abcdefghijk",title="Example",
                         status="Failed",times={"Alignment":12}))
        song.update(status="Completed",past=["private"])
        self.assertEqual(public_song(song)["upload"],"12345678901")
        song["url"]="file:///secret"
        self.assertNotIn("upload", public_song(song))

    def test_bad_identifier(self):
        self.assertIsNone(public_song(dict(id="invalid",status="Completed")))
