#!/usr/bin/env bash
# Create alerts in one project, and the email address they use.
# A person who may do that runs it once per project. Keep the address out of Git.
# It skips an alert that is already there, by its displayName. To change one, delete it first.
#   ALERT_EMAIL=you@example.org create.sh PROJECT_ID ALERT.json...
set -euo pipefail
project=${1:?give the project ID}; address=${ALERT_EMAIL:?set ALERT_EMAIL}; shift
[[ $# -gt 0 ]] || { echo "name at least one alert file" >&2; exit 2; }
token=$(gcloud auth print-access-token)
monitoring=https://monitoring.googleapis.com/v3/projects/$project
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
there=$(api "$monitoring/alertPolicies")
for alert; do
  title=$(jq -r .displayName "$alert")
  if jq -e --arg t "$title" 'any(.alertPolicies[]?; .displayName == $t)' <<<"$there" >/dev/null; then echo "already there: $title"; continue; fi
  api "$monitoring/alertPolicies" "$(jq --arg c "$channel" '.notificationChannels = [$c]' "$alert")" >/dev/null
  echo "created the alert: $title"
done
echo "$project has everything"
