#!/bin/zsh
# Explicitly run by the operator on the Pro preview. Never called by Wheel.
set -u
cd "${0:A:h:h}" || exit 1
python="$PWD/.venv/bin/python"
if [[ ! -x "$python" ]]; then
  print -u2 "This preview's Python environment is missing. No login was opened."
  exit 1
fi
print "Wheel will open IBKR's official consent screen to request read access and verify the account."
print "No order permissions are requested. Cancel if IBKR asks to end another session."
exec "$python" ops/ibkr_history_consent.py authorize
