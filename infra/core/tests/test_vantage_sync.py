import datetime as dt
import unittest
from urllib.error import HTTPError

import vantage_sync as vs

R = "https://api.runpod.io/v2"
Q = "bucketSize=day&startTime=2026-11-01T00:00:00Z&endTime=2026-12-01T00:00:00Z"


def fake_get(answers):
    calls = []

    def get(url, auth):
        calls.append((url, auth))
        return answers[url]
    get.calls = calls
    return get


def runpod_answers(endpoints=None, volumes=None):
    # Shapes measured on the real API on 2026-11-28.
    return {
        f"{R}/serverless": {"endpoints": endpoints if endpoints is not None else [
            {"id": "7k3hvqfzebg9wl", "name": "llm-b-qwen35-9b-fastapi-c37583a2"}], "pagination": {"hasNextPage": False}},
        f"{R}/network-volumes": {"networkVolumes": volumes if volumes is not None else [
            {"id": "jrpqj0kcy5", "name": "llm-b-qwen35-9b-fastapi"}], "pagination": {"hasNextPage": False}},
        f"{R}/billing/serverless?{Q}": {"records": [
            {"startTime": "2026-11-27T00:00:00Z", "endTime": "2026-11-28T00:00:00Z", "serverlessId": "7k3hvqfzebg9wl",
             "gpuAmount": 0.7394566526636481, "cpuAmount": 0, "diskAmount": 0.004166667116805911, "totalAmount": 0.743623319780454},
            {"startTime": "2026-11-20T00:00:00Z", "endTime": "2026-11-21T00:00:00Z", "serverlessId": "gonegonegone",
             "gpuAmount": 1.5, "cpuAmount": 0, "diskAmount": 0, "totalAmount": 1.5}],
            "metadata": {"totals": {"totalAmount": 2.243623319780454}}},
        f"{R}/billing/network-volumes?{Q}": {"records": [
            {"startTime": "2026-11-26T00:00:00Z", "endTime": "2026-11-27T00:00:00Z", "networkVolumeId": "jrpqj0kcy5",
             "standardAmount": 0.07388889067806304, "highPerformanceAmount": 0, "totalAmount": 0.07388889067806304}],
            "metadata": {"totals": {"totalAmount": 0.07388889067806304}}},
    }


NOV = (dt.date(2026, 11, 1), dt.date(2026, 12, 1))


class Months(unittest.TestCase):
    def test_previous_month_only_in_the_late_days(self):
        self.assertEqual(vs.months(dt.date(2026, 11, 15), 3), [NOV])
        self.assertEqual(vs.months(dt.date(2026, 12, 3), 3), [NOV, (dt.date(2026, 12, 1), dt.date(2027, 1, 1))])
        self.assertEqual(vs.months(dt.date(2027, 1, 1), 3)[0], (dt.date(2026, 12, 1), dt.date(2027, 1, 1)))


class Runpod(unittest.TestCase):
    def test_rows_tags_and_total(self):
        get = fake_get(runpod_answers())
        rows, total = vs.runpod({"RUNPOD_API_KEY": "k"}, *NOV, {}, get)
        self.assertEqual(get.calls[0][1], "Bearer k")
        # 0 amounts give no row: GPU and Disk of the endpoint, GPU of the deleted endpoint, Standard of the volume.
        self.assertEqual([(r["ServiceName"], r["ServiceSubcategory"], r["ResourceId"]) for r in rows], [
            ("Runpod Serverless", "GPU", "7k3hvqfzebg9wl"), ("Runpod Serverless", "Disk", "7k3hvqfzebg9wl"),
            ("Runpod Serverless", "GPU", "gonegonegone"), ("Runpod Network Volume", "Standard", "jrpqj0kcy5")])
        self.assertEqual(rows[0]["Tags"], '{"model": "llm-b-qwen35-9b-fastapi", "platform": "runpod"}')
        self.assertEqual(rows[2]["Tags"], '{"model": "unknown", "platform": "runpod"}')
        self.assertEqual(rows[3]["Tags"], '{"model": "llm-b-qwen35-9b-fastapi", "platform": "runpod"}')
        self.assertEqual((rows[0]["ChargePeriodStart"], rows[0]["ChargePeriodEnd"]), ("2026-11-27", "2026-11-28"))
        vs.check_total(rows, total)

    def test_a_deleted_resource_keeps_the_name_from_an_earlier_run(self):
        state = {}
        vs.runpod({"RUNPOD_API_KEY": "k"}, *NOV, state, fake_get(runpod_answers()))
        rows, _ = vs.runpod({"RUNPOD_API_KEY": "k"}, *NOV, state, fake_get(runpod_answers(endpoints=[], volumes=[])))
        self.assertEqual(rows[0]["Tags"], '{"model": "llm-b-qwen35-9b-fastapi", "platform": "runpod"}')
        self.assertEqual(state["names"]["jrpqj0kcy5"], "llm-b-qwen35-9b-fastapi")

    def test_list_follows_the_cursor(self):
        get = fake_get({
            f"{R}/serverless": {"endpoints": [{"id": "a"}], "pagination": {"hasNextPage": True, "nextCursor": "c/2"}},
            f"{R}/serverless?cursor=c%2F2": {"endpoints": [{"id": "b"}], "pagination": {"hasNextPage": False}},
        })
        self.assertEqual([e["id"] for e in vs.runpod_list("serverless", "endpoints", "a", get)], ["a", "b"])


class Shared(unittest.TestCase):
    def test_sum_check(self):
        rows = [vs.row("2026-11-01", "2026-11-02", 1.25, "S", "C", "GPU", "id", "T", {})]
        vs.check_total(rows, 1.25)
        with self.assertRaises(ValueError):
            vs.check_total(rows, 1.5)

    def test_csv_has_the_focus_header(self):
        text = vs.to_csv([vs.row("2026-11-01", "2026-11-02", 1e-05, "S", "C", "GPU", "id", "T", {"a": "b"})])
        self.assertEqual(text.splitlines()[0], ",".join(vs.COLUMNS))
        self.assertIn("0.0000100000", text)  # no scientific notation
        self.assertIn('"{""a"": ""b""}"', text)  # Tags is 1 quoted JSON cell

    def test_multipart_body(self):
        body, ctype = vs.multipart("runpod-2026-11.csv", "a,b\n")
        b = ctype.split("boundary=")[1]
        self.assertTrue(body.startswith(f"--{b}\r\n".encode()))
        self.assertIn(b'name="csv"; filename="runpod-2026-11.csv"', body)
        self.assertTrue(body.endswith(f"a,b\n\r\n--{b}--\r\n".encode()))


class FakeVantage:
    def __init__(self, existing, overwrite=False):
        self.items = list(existing)
        self.overwrite = overwrite
        self.calls = []

    def __call__(self, method, url, auth, body=None, ctype=None):
        self.calls.append((method, url.rsplit("/", 1)[-1]))
        if method == "GET":
            return {"user_costs_uploads": self.items, "links": {}}
        if method == "POST":
            name = body.split(b'filename="')[1].split(b'"')[0].decode()
            same = [u for u in self.items if u["filename"] == name]
            new = {"token": f"t{len(self.calls)}", "filename": name, "import_status": "processing"}
            if self.overwrite:  # measured 2026-11-28: the same name replaces the old upload, with a new token
                self.items = [u for u in self.items if u["filename"] != name]
            self.items.append(new)
            return new
        if method == "DELETE":
            tok = url.rsplit("/", 1)[-1]
            if tok not in [u["token"] for u in self.items]:
                raise HTTPError(url, 404, "nf", None, None)
            self.items = [u for u in self.items if u["token"] != tok]


class Replace(unittest.TestCase):
    OLD = [{"token": "t1", "filename": "runpod-2026-11.csv"}, {"token": "t2", "filename": "runpod-2026-10.csv"}]

    def test_upload_first_then_delete_only_the_same_name(self):
        v = FakeVantage(self.OLD)
        new = vs.replace("int", "Bearer x", "runpod-2026-11.csv", "a\n", v)
        self.assertEqual([c[0] for c in v.calls], ["GET", "POST", "DELETE"])
        self.assertEqual(v.calls[2][1], "t1")
        self.assertEqual(sorted(u["token"] for u in v.items), sorted(["t2", new["token"]]))

    def test_overwrite_by_name_keeps_the_new_upload(self):
        # The real API (measured 2026-11-28): the old token is gone after the upload, so its DELETE answers 404.
        v = FakeVantage(self.OLD, overwrite=True)
        new = vs.replace("int", "Bearer x", "runpod-2026-11.csv", "a\n", v)
        self.assertEqual([c[0] for c in v.calls], ["GET", "POST", "DELETE"])
        self.assertEqual(sorted(u["token"] for u in v.items), sorted(["t2", new["token"]]))


class Sync(unittest.TestCase):
    def test_skip_without_token_and_one_failure_does_not_stop_the_next(self):
        seen = []

        def bad(env, start, end, state):
            raise RuntimeError("down")

        def good(env, start, end, state):
            seen.append(start)
            state["ran"] = True
            return [vs.row("2026-11-01", "2026-11-02", 2.0, "S", "C", "GPU", "id", "T", {})], 2.0

        sources = {"bad": {"run": bad, "env": (), "late_days": 0},
                   "off": {"run": bad, "env": (), "late_days": 0},
                   "good": {"run": good, "env": ("GOOD_KEY",), "late_days": 0}}
        environ = {"VANTAGE_INTEGRATION_BAD": "i1", "VANTAGE_INTEGRATION_GOOD": "i2", "GOOD_KEY": "k",
                   "VANTAGE_API_TOKEN": "v"}
        saved = {}
        v = FakeVantage([])
        failed = vs.sync(dt.date(2026, 11, 28), environ, lambda n: {}, saved.__setitem__, v, sources)
        self.assertEqual(failed, ["bad"])
        self.assertEqual(seen, [dt.date(2026, 11, 1)])
        self.assertEqual(saved, {"good": {"ran": True}})
        self.assertEqual(v.items[0]["filename"], "good-2026-11.csv")


if __name__ == "__main__":
    unittest.main()
