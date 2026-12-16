import json
import sqlite3
import tempfile
import threading
from http.client import HTTPConnection
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

import backlog as b
import monitor


class Cancellation(TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.db = b.open_db(self.root, "owner")
        self.addCleanup(self.db.close)
        with self.db as db:
            b.submit(db,"comment","parent","author","PLtest",True)
        self.request = db.execute("SELECT * FROM requests").fetchone()

    def test_active_and_uploaded_preserved(self):
        db = self.db
        b.page(db, self.request, ["a","b","c","d"])
        active = b.claim(db, 0)
        self.assertIsNone(b.cancel(db, 1, active["track"], lambda v:False))
        self.assertEqual(b.cancel(db,1,3,lambda v:False),1)
        self.assertIsNone(b.cancel(db,1,3,lambda v:False))
        self.assertEqual(b.cancel(db,1,0,lambda v:v=="b"),1)
        b.finish(db,active,"completed",url="uploaded")
        self.assertEqual(b.next_track(db,0)["video"], "b")
        self.assertEqual(db.execute("SELECT count(*) FROM tracks WHERE result='cancelled'").fetchone()[0],2)

    def test_partial_import_race(self):
        b.page(self.db, self.request, ["a"], "next")
        self.assertEqual(b.cancel(self.db,1,0,lambda v:False),1)
        b.page(self.db, self.request, ["b"])
        self.assertIsNone(b.next_track(self.db,0))
        self.assertIsNone(b.cancel(self.db,1,0,lambda v:False))

    def test_http(self):
        b.page(self.db, self.request, ["abcdefghijk"])
        with monitor.ThreadingHTTPServer(("127.0.0.1",0),monitor.Handler) as server, patch.object(
                monitor,"JOBS",self.root), patch.object(monitor,"read",return_value={"channel":"owner"}):
            threading.Thread(target=server.serve_forever,daemon=True).start()
            try:
                def send(origin, token):
                    c = HTTPConnection(*server.server_address,timeout=3)
                    c.request("POST","/cancel",json.dumps(dict(request=1,track=1)),
                              {"Host":"127.0.0.1:8765","Origin":origin,"X-KTV-Token":token,
                               "Content-Type":"application/json"})
                    r = c.getresponse()
                    r.read()
                    c.close()
                    return r.status
                local = "http://127.0.0.1:8765"
                self.assertEqual(send("https://example.org",monitor.TOKEN),403)
                self.assertEqual(send(local,"invalid"),403)
                self.assertEqual(send(local,monitor.TOKEN),200)
                self.assertEqual(send(local,monitor.TOKEN),409)
            finally:
                server.shutdown()
