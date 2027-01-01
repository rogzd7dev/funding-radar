#!/usr/bin/env python3
"""Full-package compliance scan for the funding-radar release.

Walks every file under this directory (skipping .git and __pycache__) and
fails on: CJK characters, escaped CJK sequences in backslash-u form,
dollar signs, banned wording, and credential-shaped strings.
Prints one line per file plus a summary; exit code 1 on any hit.

Banned words and credential patterns are assembled from fragments so
this scanner does not trip its own checks.
"""
import os
import re
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
SKIP_DIRS = {".git", "__pycache__", "snapshot"}  # snapshot: default report output
SKIP_FILES = {"scan_report.txt"}  # the scan report itself is generated output

BANNED = [
    "guaran" + "tee",
    "guaran" + "teed",
    "risk" + "-free",
    "risk" + " free",
    "zero" + " risk",
    "assured" + " return",
    "steady" + " profit",
    "easy" + " profit",
]
ESCAPED_CJK = re.compile(r"\\u[4-9][0-9a-fA-F]{3}")
SECRET = re.compile(
    r"(?i)(api[_-]?key|secret|token|passwd|password)\s*[:=]\s*[\"']?[A-Za-z0-9_\-]{8,}"
    r"|BEGIN [A-Z ]*" + "PRIV" + r"ATE KEY"
    r"|seed\s+" + "phr" + "ase"
    r"|" + "xp" + "rv"
)


def cjk_count(text):
    return sum(1 for ch in text if 0x4E00 <= ord(ch) <= 0x9FFF)


def main():
    bad = 0
    files = 0
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for name in sorted(filenames):
            if name in SKIP_FILES and dirpath == ROOT:
                continue
            path = os.path.join(dirpath, name)
            rel = os.path.relpath(path, ROOT)
            data = open(path, "rb").read()
            files += 1
            try:
                text = data.decode("utf-8")
            except UnicodeDecodeError:
                print(rel, "FAIL not-utf8")
                bad += 1
                continue
            problems = []
            if chr(36) in text:
                problems.append("dollar")
            cjk = cjk_count(text)
            if cjk:
                problems.append("cjk=%d" % cjk)
            esc = len(ESCAPED_CJK.findall(text))
            if esc:
                problems.append("escaped_cjk=%d" % esc)
            low = text.lower()
            for word in BANNED:
                if word in low:
                    problems.append("banned:" + word)
            sec = SECRET.findall(text)
            if sec:
                problems.append("secret_like=%d" % len(sec))
            print(rel, "OK" if not problems else "FAIL " + ",".join(problems))
            if problems:
                bad += 1
    print("FILES", files, "BAD", bad)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
