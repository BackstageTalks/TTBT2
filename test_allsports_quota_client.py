"""Offline portable client boundary tests (no provider or control requests)."""
import io
import json
import unittest
from allsports_quota_client import AccountClient, CONTROL, HOST, Stop

class Reply(io.BytesIO):
    def __init__(self,status,raw,headers=None):
        super().__init__(raw)
        self.status=status
        self.headers=headers or {}

class Wire:
    def __init__(self):
        self.calls=[]
        self.failure=None

    def open(self,req,timeout):
        self.calls.append(req.full_url)
        if req.full_url==CONTROL+"reserve":
            if self.failure=="reserve":
                raise TimeoutError
            return Reply(200,b'{"ok":true,"nonce":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}')
        if req.full_url==CONTROL+"finish":
            if self.failure=="finish":
                raise TimeoutError
            body=json.loads(req.data)
            if self.failure=="provider":
                assert body["status"]==429
                return Reply(409,b'{"error":"quota_held"}')
            assert body["status"]==200
            assert body["headers"]["x-ratelimit-requests-limit"]=="100"
            return Reply(200,b'{"ok":true,"status":"observed"}')
        assert req.full_url.startswith("https://"+HOST+"/api/")
        return Reply(429 if self.failure=="provider" else 200,b"{}",
                     {"x-ratelimit-requests-limit":"100",
                      "x-ratelimit-requests-remaining":"80",
                      "x-ratelimit-requests-reset":"60000"})

class TestClient(unittest.TestCase):
    def make(self,wire,repo,enabled=True):
        return AccountClient(repo,"RA","synthetic",b"p"*32,"t"*32,
                             enabled=enabled,opener=wire)

    def test_exact_sequence(self):
        for repo, path in (("TTBT2","/api/table-tennis/test"),("HBT2","/api/handball/test")):
            wire=Wire()
            client=self.make(wire,repo)
            self.assertEqual(client.get(path),(200,b"{}"))
            self.assertEqual(wire.calls,[CONTROL+"reserve","https://"+HOST+path,CONTROL+"finish"])

    def test_disabled_and_wrong_path_never_reserve(self):
        wire=Wire()
        with self.assertRaises(Stop):
            self.make(wire,"TTBT2",False).get("/api/table-tennis/test")
        with self.assertRaises(Stop):
            self.make(wire,"TTBT2").get("/api/handball/test")
        self.assertEqual(wire.calls,[])

    def test_no_retry_or_fallback(self):
        for failure,count in (("reserve",1),("provider",3),("finish",3)):
            wire=Wire()
            wire.failure=failure
            client=self.make(wire,"TTBT2")
            with self.assertRaises(Stop):
                client.get("/api/table-tennis/test")
            with self.assertRaises(Stop):
                client.get("/api/table-tennis/test")
            self.assertEqual(len(wire.calls),count)

if __name__=="__main__":
    unittest.main()
