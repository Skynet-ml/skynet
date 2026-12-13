# Sign in to Skynet staging or a PR preview with a test account.
# Usage (bash or zsh), from the repository root: export the account email as
# <PREFIX>_EMAIL, set the variables below, then source the script:
#   export PREFIX=SKYNET_TEST APP=https://staging.skynetml.com API=https://api-staging.skynetml.com
#   . .agents/skills/skynet-test-accounts/login.sh
# Each run emails a new sign-in code and reads it from the Resend inbox, so the
# AWS profile skynet must be signed in. Set ACCOUNT_PY when you run from
# another folder. Sets TOKEN and nothing else. Prints only HTTP statuses.
if [ -z "$APP" ] || [ -z "$API" ] || [ -z "$PREFIX" ]; then
  echo 'login: set APP, API and PREFIX first, then source this script' >&2
  # exit runs only when the script is executed instead of sourced.
  # shellcheck disable=SC2317
  return 1 2>/dev/null || exit 1
fi
# Command substitution keeps the token out of the terminal and the process list.
TOKEN=$(python3 "${ACCOUNT_PY:-.agents/skills/skynet-test-accounts/account.py}" token)
# The bearer header goes to curl on stdin, so the token does not show in the process list.
printf 'authorization: Bearer %s\n' "$TOKEN" | curl -s --doh-url https://cloudflare-dns.com/dns-query -o /dev/null -w 'login check: HTTP %{http_code}\n' -H @- "$API/account/experience"
