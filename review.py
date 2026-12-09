"""
Finish an application yourself in a visible browser — for CAPTCHAs, edits, or questions only you can answer.

    venv/bin/python review.py <packet-id | issue-number>
    venv/bin/python review.py --list            # packets waiting for review

A Chromium window opens with the form filled in and your tailored resume attached. Check everything,
fix what you want, solve any CAPTCHA, and click Submit yourself. When the portal confirms, the issue is
closed with the `applied` label (the next CI run records it).
"""
import os
import subprocess
import sys

if not (os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")):
    try:
        os.environ["GITHUB_TOKEN"] = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True,
                                                    timeout=10).stdout.strip()
    except Exception:
        pass

import review_flow  # noqa: E402  (needs the token in the environment first)


def _list():
    if not os.path.isdir(review_flow.REVIEW_DIR):
        print("No review packets yet.")
        return
    for pid in sorted(os.listdir(review_flow.REVIEW_DIR)):
        try:
            job, ans, _ = review_flow.load_packet(pid)
            print(f"{pid:70} fit {job.get('fit_score') or 0:>5.1f}  {ans.get('status')}")
        except Exception:
            continue


def main(arg):
    if arg == "--list":
        return _list()
    import assist   # the assisted browser: prefilled form, you log in / solve CAPTCHA / submit
    return assist.main(arg)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print(__doc__)
        sys.exit(1)
    sys.exit(main(sys.argv[1]))
