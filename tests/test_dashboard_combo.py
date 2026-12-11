"""The SMC + pattern list keeps a confirmed setup only while the latest close is still beyond its confirmation.

The rule lives in the dashboard's JavaScript (comboRows), so this test runs that function in Node.
It is skipped when Node is not installed (GitHub's runners have it).
"""
import json
import os
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
with open(os.path.join(ROOT, "main-dashboard", "index.html"), encoding="utf-8") as fh:
    HTML = fh.read()
CHUNK = HTML[HTML.index("const REV = {"):HTML.index("/* ---------- generic compact table ---------- */")]

HARNESS = r"""
const NSE_TF = '1h';
const state = {f: {win: 10}};
const SIG = {STRONG_LOW: 1, WEAK_LOW: 1, STRONG_HIGH: 1, WEAK_HIGH: 1};
let LIVE = [];
const symbolOk = () => true;
const signalsIn = (s, win) => s.sigs;
__CHUNK__
const M = 300;                                     // the bear list is the bull list mirrored around M
function stock(side, p, last) {
  const bear = side === 'high';
  const rows = [];                                 // [high, low, close] in bull space
  for (let i = 0; i < 29; i++) {
    if (i < p - 8) rows.push([111, 109, 110]);
    else if (i < p) rows.push([109, 107, 108]);    // the 8 candles of decline before the pattern
    else if (i === p) rows.push([103, 100.5, 102]);  // the pattern: high 103, low 100.5
    else rows.push([105, 102, 104]);               // p + 1 closes at 104, above 103: confirmed
  }
  rows.push(p + 1 === 29 ? [105, 102, 104] : [Math.max(104, last + 0.5), 102, last]);
  const cs = rows.map((r, i) => bear ? ['T' + i, M - r[2], M - r[1], M - r[0], M - r[2]] : ['T' + i, r[2], r[0], r[1], r[2]]);
  const m = bear ? {top_signal: 'STRONG_HIGH', top_signal_price: M - 100, top_bars_since: 15, top_signal_time: 'x', bearish_rank_score: 90}
                 : {bottom_signal: 'STRONG_LOW', bottom_signal_price: 100, bottom_bars_since: 15, bottom_signal_time: 'x', bullish_rank_score: 90};
  return {symbol: 'TEST', price: bear ? M - last : last, smc: m, context: {atr: 2}, candles: cs,
          sigs: [{dir: bear ? 'bear' : 'bull', name: bear ? 'Shooting Star' : 'Hammer', confirm: 'pending', since: 29 - p, len: 1,
                  score: 80, group: 'candle', stop: bear ? M - 100.5 : 100.5}]};
}
const out = [];
for (const side of ['low', 'high']) {
  for (const [p, last] of [[20, 104], [20, 103.5], [20, 102.5], [28, 104]]) {
    LIVE = [stock(side, p, last)];
    const rows = comboRows(side, false);
    out.push({side, p, last, listed: rows.length === 1, hold: rows.length ? rows[0].hold : null, status: rows.length ? rows[0].status : null});
  }
}
console.log(JSON.stringify(out));
"""


def run(mode):
    marker = "const COMBO_HOLD = 'trigger';"
    assert CHUNK.count(marker) == 1
    js = HARNESS.replace("__CHUNK__", CHUNK.replace(marker, "const COMBO_HOLD = '%s';" % mode))
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as fh:
        fh.write(js)
        path = fh.name
    try:
        res = subprocess.run(["node", path], capture_output=True, text=True, timeout=60)
    finally:
        os.unlink(path)
    assert res.returncode == 0, res.stderr
    return {(r["side"], r["p"], r["last"]): r for r in json.loads(res.stdout)}


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class ComboHolds(unittest.TestCase):
    def test_trigger_mode_keeps_it_while_beyond_the_pattern(self):
        got = run("trigger")
        for side, hold in (("low", 103), ("high", 197)):
            self.assertTrue(got[(side, 20, 104)]["listed"], side)
            self.assertEqual(got[(side, 20, 104)]["hold"], hold)
            self.assertTrue(got[(side, 20, 103.5)]["listed"], side)           # fell back a little, still beyond the pattern
            self.assertFalse(got[(side, 20, 102.5)]["listed"], side)          # back inside the pattern: dropped
            self.assertTrue(got[(side, 28, 104)]["listed"], side)             # confirmed on the very latest candle

    def test_close_mode_is_stricter(self):
        got = run("close")
        for side, hold in (("low", 104), ("high", 196)):
            self.assertTrue(got[(side, 20, 104)]["listed"], side)
            self.assertEqual(got[(side, 20, 104)]["hold"], hold)
            self.assertFalse(got[(side, 20, 103.5)]["listed"], side)          # below the confirming close: dropped
            self.assertFalse(got[(side, 20, 102.5)]["listed"], side)
            self.assertTrue(got[(side, 28, 104)]["listed"], side)             # latest candle IS the confirming candle

    def test_off_keeps_the_old_behaviour(self):
        got = run("off")
        for side in ("low", "high"):
            for key in ((side, 20, 104), (side, 20, 103.5), (side, 20, 102.5), (side, 28, 104)):
                self.assertTrue(got[key]["listed"], key)
                self.assertIsNone(got[key]["hold"])
                self.assertEqual(got[key]["status"], "confirmed")


if __name__ == "__main__":
    unittest.main()
