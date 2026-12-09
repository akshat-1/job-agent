#!/bin/sh
# macOS: double-click this file in Finder to run the Job Agent setup wizard in Terminal.
# (First time only, if macOS says it can't verify the developer: right-click > Open > Open.)
cd "$(dirname "$0")" || exit 1
./setup.sh "$@"
status=$?
echo
if [ "$status" -eq 0 ]; then
  echo "Setup finished. Next: open http://localhost:8765 or run  venv/bin/python main.py --help"
else
  echo "Setup stopped (exit code $status). Double-click this file again to continue."
fi
printf "Press Return to close this window. "
read -r _
exit "$status"
