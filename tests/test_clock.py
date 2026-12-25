"""Runs the scripts inside the hourly workflows against a stand-in for GitHub's command line tool."""
import json, os, re, shutil, subprocess, tempfile, textwrap, time, unittest
from pathlib import Path

FLOWS = Path(__file__).resolve().parent.parent / ".github" / "workflows"
GH = """#!/bin/sh
if [ "$2" != -X ]; then exec jq -r "$4" "$DIR/runs.json"; fi
echo "$(basename "$(dirname "$4")") $6" >> "$DIR/started"
if grep -qs "$(basename "$(dirname "$4")")" "$DIR/broken"; then sed -i.bak 1d "$DIR/broken"; exit 1; fi
"""


def script(flow):
    return textwrap.dedent(re.search(r"^( *)run: \|\n((?:\1  .*\n?)+)", (FLOWS / flow).read_text(), re.M)[2])


def ran(status, began, took=None):
    """A run that began so many minutes ago."""
    t = lambda ago: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - ago * 60))
    return {"status": status, "created_at": t(began), "updated_at": t(began - (took or 0))}


@unittest.skipUnless(shutil.which("jq") and shutil.which("bash"), "needs jq and bash")
class Clock(unittest.TestCase):
    def go(self, flow, runs, broken=()):
        """(workflows started, exit code, output)"""
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            for name, text in (("gh", GH), ("sleep", "#!/bin/sh\n")):
                (d / name).write_text(text)
                (d / name).chmod(0o755)
            (d / "runs.json").write_text(json.dumps({"workflow_runs": runs}))
            (d / "broken").write_text("".join(b + "\n" for b in broken))
            r = subprocess.run(["bash", "-e", "-c", script(flow)], capture_output=True, text=True, timeout=20, env={
                "PATH": f"{d}:{os.environ['PATH']}", "DIR": str(d), "GITHUB_REPOSITORY": "o/r", "GITHUB_REF_NAME": "main"})
            started = d / "started"
            return started.read_text().split("\n")[:-1] if started.exists() else [], r.returncode, r.stdout + r.stderr

    BOTH = ["hourly.yml ref=main", "site.yml ref=main"]

    def test_a_round_that_waited_starts_the_next_round_and_a_scan(self):
        self.assertEqual(self.go("hourly.yml", [ran("in_progress", 59)])[:2], (self.BOTH, 0))

    def test_without_a_wait_timer_it_stops_instead_of_looping(self):
        for runs in ([ran("in_progress", 0)], [ran("in_progress", 0), ran("completed", 1, 1), ran("completed", 2, 1), ran("completed", 90, 60)]):
            started, code, out = self.go("hourly.yml", runs[:3])
            self.assertEqual((started, code), ([], 0))
            self.assertIn("Set the wait timer", out)

    def test_skipping_one_wait_by_hand_does_not_stop_it(self):
        self.assertEqual(self.go("hourly.yml", [ran("in_progress", 3), ran("completed", 63, 60)])[0], self.BOTH)

    def test_a_refused_start_is_tried_again_and_never_blocks_the_scan(self):
        started, code, _ = self.go("hourly.yml", [ran("in_progress", 59)], ["hourly.yml"] * 2)
        self.assertEqual((started, code), (["hourly.yml ref=main"] * 3 + ["site.yml ref=main"], 0))
        started, code, _ = self.go("hourly.yml", [ran("in_progress", 59)], ["hourly.yml"] * 9)
        self.assertEqual((started[-1], code), ("site.yml ref=main", 1))

    def test_a_scan_starts_the_clock_only_when_no_round_is_waiting(self):
        for status in ("waiting", "pending", "queued"):
            self.assertEqual(self.go("site.yml", [ran(status, 5), ran("completed", 70, 60)])[:2], ([], 0))
        for runs in ([], [ran("completed", 70, 60)], [ran("in_progress", 60)]):
            self.assertEqual(self.go("site.yml", runs)[:2], (["hourly.yml ref=main"], 0))

    def test_a_paused_clock_does_not_make_the_scan_look_failed(self):
        started, code, out = self.go("site.yml", [ran("completed", 70, 60)], ["hourly.yml"])
        self.assertEqual((started, code), (["hourly.yml ref=main"], 0))
        self.assertIn("::warning::", out)

    def test_the_backup_steps_in_only_when_the_last_scan_is_old(self):
        self.assertEqual(self.go("backup.yml", [ran("completed", 62, 15)])[:2], ([], 0))
        self.assertEqual(self.go("backup.yml", [ran("completed", 80, 15)])[:2], (["site.yml ref=main"], 0))


if __name__ == "__main__":
    unittest.main()
