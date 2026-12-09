#!/usr/bin/env sh
# Linux / macOS launcher for the setup wizard: finds Python 3.11+ and runs it.
cd "$(dirname "$0")" || exit 1
for p in python3.14 python3.13 python3.12 python3.11 python3 python; do
  if command -v "$p" >/dev/null 2>&1 && "$p" -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then
    exec "$p" setup_wizard.py "$@"
  fi
done
echo "Python 3.11 or newer is required: https://www.python.org/downloads/" >&2
if [ "$(uname -s)" = "Darwin" ]; then
  echo "macOS: install it from that page (the python.org installer), or with Homebrew:  brew install python@3.13" >&2
  echo "The python3 that ships with macOS / Xcode is 3.9, which is too old." >&2
fi
exit 1
