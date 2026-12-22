#!/bin/zsh
# Double-click to start BigSheet. Close this window to stop it.
cd "$(dirname "$0")" || exit 1
if [ ! -x .venv/bin/python ]; then
  echo "First start: setting up..."
  python3 -m venv .venv && .venv/bin/pip install -q -r requirements.txt || { echo "Setup failed."; read -r; exit 1; }
fi
if curl -s -o /dev/null http://localhost:8765/; then open http://localhost:8765; exit 0; fi
echo "BigSheet is running at http://localhost:8765 - close this window to stop it."
exec .venv/bin/python server.py --open
