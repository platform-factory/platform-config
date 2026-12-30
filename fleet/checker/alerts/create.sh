#!/usr/bin/env bash
# Create the email address, the count of passing checks and the two alerts in one project.
# A person who may do that runs it once per project. Keep the address out of Git.
# It skips what is already there, so run it again if it stops halfway. Google may need a few
# minutes before an alert can use a new count.
#   ALERT_EMAIL=you@example.org create.sh PROJECT_ID
set -euo pipefail
project=${1:?give the project ID}; address=${ALERT_EMAIL:?set ALERT_EMAIL}
cd "$(dirname "$0")"
token=$(gcloud auth print-access-token)
monitoring=https://monitoring.googleapis.com/v3/projects/$project
logging=https://logging.googleapis.com/v2/projects/$project
api() { # URL, and a body to send
  local send=(); [[ $# == 1 ]] || send=(-X POST -H "Content-Type: application/json" --data-binary "$2")
  curl -q -fsS --max-time 30 -H @<(echo "Authorization: Bearer $token") -H "x-goog-user-project: $project" \
    ${send[@]+"${send[@]}"} "$1"
}

channel=$(api "$monitoring/notificationChannels" |
  jq -r --arg a "$address" '[.notificationChannels[]? | select(.labels.email_address == $a) | .name][0] // empty')
if [[ -z $channel ]]; then
  channel=$(api "$monitoring/notificationChannels" "$(jq -n --arg a "$address" \
    '{type: "email", displayName: "Platform alerts", labels: {email_address: $a}}')" | jq -r .name)
  echo "created the email channel"
fi
if ! api "$logging/metrics" | jq -e 'any(.metrics[]?; .name == "platform_checker_passed")' >/dev/null; then
  api "$logging/metrics" "$(cat passed.json)" >/dev/null
  echo "created the count"
fi
for alert in wrong silent; do
  title=$(jq -r .displayName "$alert.json")
  if api "$monitoring/alertPolicies" | jq -e --arg t "$title" 'any(.alertPolicies[]?; .displayName == $t)' >/dev/null; then continue; fi
  api "$monitoring/alertPolicies" "$(jq --arg c "$channel" '.notificationChannels = [$c]' "$alert.json")" >/dev/null
  echo "created the alert: $title"
done
echo "$project has everything"
