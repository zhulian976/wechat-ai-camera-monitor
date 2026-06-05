#!/bin/bash
set -euo pipefail

WORKDIR="${WORKDIR:-$(cd "$(dirname "$0")" && pwd)}"
cd "$WORKDIR"

if [ ! -f .env ]; then
  echo "Missing .env. Copy .env.example to .env and fill in real credentials first."
  exit 1
fi

set -a
# shellcheck disable=SC1091
source .env
set +a

mkdir -p "${LOG_DIR:-$WORKDIR/logs}"

python3 -m pip install -r requirements.txt
python3 -c "from database import init_db; init_db(); print('database initialized')"

screen -dmS monitor_api bash -c "cd '$WORKDIR' && set -a && source .env && set +a && python3 api_server.py 2>&1 | tee '${LOG_DIR:-$WORKDIR/logs}/api.log'"
sleep 2
screen -dmS monitor_poll bash -c "cd '$WORKDIR' && set -a && source .env && set +a && python3 poller.py 2>&1 | tee '${LOG_DIR:-$WORKDIR/logs}/poll.log'"

echo "Deployment finished."
echo "Health check: curl http://127.0.0.1:5000/health"
echo "API screen: screen -r monitor_api"
echo "Poller screen: screen -r monitor_poll"
