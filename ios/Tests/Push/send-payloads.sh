#!/usr/bin/env bash
# Sends the synthetic payloads of this folder to a simulator and asks what the person sees. It runs only on a Mac.
#
# Before: open the simulator, install the app, sign in with a test account, and turn on notifications in the
# Account tab. The chat and the run of the payloads do not exist, so their screens say "not found". That is correct.
#
#   ios/Tests/Push/send-payloads.sh [closed|background|front|sheet|all]
#
# SIMULATOR is a device id (the open simulator without it). BUNDLE_ID is the app (staging without it).
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")"
device=${SIMULATOR:-booted}
app=${BUNDLE_ID:-com.skynetml.ios.staging}
failed=0

send() { xcrun simctl push "$device" "$app" "push-$1.json" >/dev/null; }
leave() { xcrun simctl launch "$device" com.apple.Preferences >/dev/null; }
close_app() { xcrun simctl terminate "$device" "$app" >/dev/null 2>&1 || true; }

expect() {
  local answer
  read -r -p "  $1 [y/n] " answer
  if [[ "$answer" != y ]]; then
    echo "  FAILED: $1"
    failed=1
  fi
}

screen_of() {
  case $1 in
    chat-*) echo "one chat in the Chat tab" ;;
    run-*) echo "one run in the Runs tab" ;;
    *) echo "the Inbox tab" ;;
  esac
}

# Each payload, with a tap on the notification.
tap_each() {
  local file name
  for file in push-*.json; do
    name=${file#push-}
    name=${name%.json}
    if [[ "$1" == closed ]]; then close_app; fi
    leave
    sleep 1
    send "$name"
    echo "$1: $name. Tap the notification."
    expect "The app opened $(screen_of "$name")."
  done
}

front() {
  xcrun simctl launch "$device" "$app" >/dev/null
  echo "front: go to the Account tab."
  expect "The Account tab is open."
  send run-finished
  expect "A banner came. Tap it: one run is open."
  send run-finished
  expect "The run is on the screen, and no banner came."
  send chat-approval
  expect "A banner came. Tap it: one chat is open."
  send chat-approval
  expect "The chat is on the screen, and no banner came."
}

# An open sheet must not cover the screen of the notification.
sheet() {
  local open
  xcrun simctl launch "$device" "$app" >/dev/null
  for open in "a file of a run" "the details of a step in a chat" "the model list of a chat" \
    "a web page from a chat" "the photo picker" "the question before a sign-out" "Licenses in the Account tab"; do
    echo "sheet: open $open."
    expect "It is open."
    send run-finished
    expect "A banner came. Tap it: it closed, and one run is on the screen."
    send run-finished
    expect "The run is on the screen, and no banner came."
  done
}

case ${1:-all} in
  closed | background) tap_each "$1" ;;
  front) front ;;
  sheet) sheet ;;
  all)
    tap_each closed
    tap_each background
    front
    sheet
    ;;
  *)
    echo "usage: $0 [closed|background|front|sheet|all]" >&2
    exit 2
    ;;
esac
if [[ $failed == 0 ]]; then echo "All checks passed."; fi
exit $failed
