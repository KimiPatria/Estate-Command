#!/usr/bin/env bash
# Run a command on the demo server (as root) through Systems Manager and print
# its output. No SSH.   remote.sh 'docker compose -f /opt/estate/docker-compose.yml ps'
set -euo pipefail
export AWS_PAGER="" MSYS_NO_PATHCONV=1 PYTHONUTF8=1
cd "$(dirname "$0")"
. ./state.local
REGION=ap-southeast-3
PY=$(command -v python || command -v python3)
[ -x /c/Users/DP/anaconda3/python.exe ] && PY=/c/Users/DP/anaconda3/python.exe

"$PY" -c 'import json,sys; json.dump({"commands":[sys.argv[1]],"executionTimeout":["3600"]}, open("command.local.json","w"))' "$1"
ID=$(aws ssm send-command --region $REGION --instance-ids "$INSTANCE_ID" --document-name AWS-RunShellScript \
  --parameters file://command.local.json --query Command.CommandId --output text | tr -d '\r')
rm -f command.local.json
while :; do
  STATUS=$(aws ssm get-command-invocation --region $REGION --command-id "$ID" --instance-id "$INSTANCE_ID" \
    --query Status --output text 2>/dev/null | tr -d '\r' || echo Pending)
  case $STATUS in Pending|InProgress|Delayed) sleep 5 ;; *) break ;; esac
done
aws ssm get-command-invocation --region $REGION --command-id "$ID" --instance-id "$INSTANCE_ID" \
  --query '[StandardOutputContent,StandardErrorContent]' --output text
echo "[remote: $STATUS]"
[ "$STATUS" = Success ]
