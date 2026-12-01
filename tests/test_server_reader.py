"""The optional Vercel reader (server/api/reel.js) answers only a caller with the owner's token.

Without that, anyone who found the URL could read Instagram through it, with the owner's IG_COOKIE session when one
is set. The handler runs in Node with a fake fetch: no network, no real reel data."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

HANDLER = Path(__file__).resolve().parents[1] / "server" / "api" / "reel.js"
TOKEN = "t" * 24

DRIVER = r"""
const handler = require(process.argv[2]);
const answers = {
  ok: async () => ({ status: 200, text: async () => JSON.stringify({ items: [{ caption: { text: "A caption" },
    user: { username: "someone" }, video_versions: [{ url: "https://video.example/v.mp4" }] }] }) }),
  boom: async () => { throw new Error("secret detail at /var/task/internal"); },
  slow: async () => { const e = new Error("timed out"); e.name = "TimeoutError"; throw e; },
};
async function run(c) {
  delete process.env.READER_TOKEN; delete process.env.IG_COOKIE;
  Object.assign(process.env, c.env || {});
  const calls = [];
  global.fetch = async (url, opts) => { calls.push({ url, cookie: opts.headers.Cookie || "", signal: !!opts.signal }); return answers[c.fetch || "ok"](); };
  const res = { statusCode: 0, headers: {}, body: null };
  res.setHeader = (k, v) => { res.headers[k.toLowerCase()] = v; };
  res.status = (s) => { res.statusCode = s; return res; };
  res.json = (b) => { res.body = b; return res; };
  res.end = () => res;
  await handler({ method: c.method || "GET", headers: c.headers || {}, query: c.query || {} }, res);
  return { status: res.statusCode, headers: res.headers, body: res.body, calls };
}
(async () => {
  const cases = JSON.parse(require("fs").readFileSync(process.argv[3], "utf8"));
  const out = {};
  for (const [name, c] of Object.entries(cases)) out[name] = await run(c);
  console.log(JSON.stringify(out));
})();
"""


def run_cases(tmp_path, cases):
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    driver = tmp_path / "driver.js"
    driver.write_text(DRIVER, encoding="utf-8")
    data = tmp_path / "cases.json"
    data.write_text(json.dumps(cases), encoding="utf-8")
    done = subprocess.run([node, str(driver), str(HANDLER), str(data)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


AUTH = {"authorization": f"Bearer {TOKEN}"}
CODE = {"code": "ABCDEabcde1"}


def test_the_reader_answers_only_its_owner(tmp_path):
    got = run_cases(tmp_path, {
        "no_token_set": {"query": CODE, "headers": AUTH},
        "short_token_set": {"env": {"READER_TOKEN": "short"}, "query": CODE, "headers": {"authorization": "Bearer short"}},
        "no_header": {"env": {"READER_TOKEN": TOKEN}, "query": CODE},
        "wrong_token": {"env": {"READER_TOKEN": TOKEN}, "query": CODE, "headers": {"authorization": "Bearer " + "x" * 24}},
        "post": {"env": {"READER_TOKEN": TOKEN}, "method": "POST", "query": CODE, "headers": AUTH},
        "preflight": {"env": {"READER_TOKEN": TOKEN}, "method": "OPTIONS", "headers": AUTH},
        "long_code": {"env": {"READER_TOKEN": TOKEN}, "query": {"code": "A" * 41}, "headers": AUTH},
    })
    assert got["no_token_set"]["status"] == 503 and got["short_token_set"]["status"] == 503  # not set up: nobody is served
    assert got["no_header"]["status"] == 401 and got["wrong_token"]["status"] == 401
    assert got["post"]["status"] == 405 and got["preflight"]["status"] == 405
    assert got["long_code"]["status"] == 400
    for name, r in got.items():
        assert r["calls"] == [], name  # Instagram is never asked for a caller who is refused
        assert "access-control-allow-origin" not in r["headers"], name  # no web page may call it from a visitor's browser
        assert r["headers"].get("cache-control") == "private, no-store", name


def test_the_owner_reads_a_reel_and_errors_stay_private(tmp_path):
    got = run_cases(tmp_path, {
        "ok": {"env": {"READER_TOKEN": TOKEN, "IG_COOKIE": "sessionid=placeholder"}, "query": CODE, "headers": AUTH},
        "by_url": {"env": {"READER_TOKEN": TOKEN}, "query": {"url": "https://www.instagram.com/reel/ABCDEabcde1/"}, "headers": AUTH},
        "boom": {"env": {"READER_TOKEN": TOKEN}, "query": CODE, "headers": AUTH, "fetch": "boom"},
        "slow": {"env": {"READER_TOKEN": TOKEN}, "query": CODE, "headers": AUTH, "fetch": "slow"},
    })
    ok = got["ok"]
    assert ok["status"] == 200 and ok["body"]["ok"] and ok["body"]["caption"] == "A caption" and ok["body"]["code"] == "ABCDEabcde1"
    assert ok["calls"][0]["url"].startswith("https://www.instagram.com/api/v1/media/")
    assert ok["calls"][0]["cookie"] == "sessionid=placeholder" and ok["calls"][0]["signal"]  # every Instagram request has a time limit
    assert got["by_url"]["status"] == 200 and got["by_url"]["body"]["code"] == "ABCDEabcde1"
    assert got["boom"]["status"] == 500 and "secret" not in json.dumps(got["boom"]["body"])  # details stay in the server log
    assert got["slow"]["status"] == 504
