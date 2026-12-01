#!/usr/bin/env bash
# Tests that deploy.sh adds the production-<sha> tag to each production image
# before it changes ECS, so the ECR lifecycle policy keeps those images.
set -euo pipefail

for command in grep jq; do
  command -v "$command" >/dev/null 2>&1 || {
    printf 'missing test command: %s\n' "$command" >&2
    exit 1
  }
done

repo_root="$(cd "$(dirname "$0")/../../../.." && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
mkdir -p "$tmp/bin"

cat >"$tmp/bin/aws" <<'SH'
#!/usr/bin/env bash
set -euo pipefail
printf '%s\n' "$*" >>"$TEST_AWS_LOG"
account=123456789012
args="$*"
case "$args" in
  *"ssm get-parameter"*)
    env="${args#*--name /skynet/}"
    env="${env%%/*}"
    jq -nc --arg env "$env" --arg sfx "-$env" '{
      cluster: "skynet-\($env)",
      frontend_tag_sfx: $sfx,
      ecr: {
        backend: "123456789012.dkr.ecr.us-east-2.amazonaws.com/skynet/backend",
        frontend: "123456789012.dkr.ecr.us-east-2.amazonaws.com/skynet/frontend",
        litellm: "123456789012.dkr.ecr.us-east-2.amazonaws.com/skynet/litellm"
      },
      families: {backend: "skynet-\($env)-backend", migrate: "skynet-\($env)-migrate"},
      services: ["skynet-\($env)-backend"],
      subnets: ["subnet-1"],
      security_groups: {migrate: "sg-1"},
      assign_public_ip: false
    }'
    ;;
  *"ecr describe-images"*"imageDigest"*)
    printf '%s\n' "sha256:${TEST_EXISTING_DIGEST:-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa}"
    ;;
  *"ecr describe-images"*) ;;
  *"ecr batch-get-image"*)
    printf '%s\n' '{"images":[{"imageId":{"imageDigest":"sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"},"imageManifest":"{\"schemaVersion\":2}","imageManifestMediaType":"application/vnd.oci.image.manifest.v1+json"}]}'
    ;;
  *"ecr put-image"*)
    case "${TEST_PUT_IMAGE:-ok}" in
      ok) ;;
      exists)
        printf '%s\n' 'An error occurred (ImageAlreadyExistsException)' >&2
        exit 254
        ;;
      *)
        printf '%s\n' 'An error occurred (AccessDeniedException)' >&2
        exit 254
        ;;
    esac
    ;;
  *"sts get-caller-identity"*) printf '%s\n' "$account" ;;
  *"ecs list-task-definitions"*)
    family="${args#*--family-prefix }"
    family="${family%% *}"
    printf '%s\n' "arn:aws:ecs:us-east-2:$account:task-definition/$family:1"
    ;;
  *"ecs describe-task-definition"*"--include TAGS"*)
    family="${args#*task-definition/}"
    family="${family%%:*}"
    env="${family#skynet-}"
    key="${env#*-}"
    env="${env%%-*}"
    printf 'arn:aws:iam::%s:role/skynet-%s-%s-exec\tarn:aws:iam::%s:role/skynet-%s-%s-task\t%s\n' \
      "$account" "$env" "$key" "$account" "$env" "$key" "$env"
    ;;
  *"ecs describe-task-definition"*)
    printf '%s\n' '{"family":"f","containerDefinitions":[{"image":"old","environment":[]}]}'
    ;;
  *"ecs register-task-definition"*)
    printf '%s\n' "arn:aws:ecs:us-east-2:$account:task-definition/new:2"
    ;;
  *"ecs run-task"*) printf '%s\n' "arn:aws:ecs:us-east-2:$account:task/c/1" ;;
  *"ecs describe-tasks"*"lastStatus"*) printf '%s\n' STOPPED ;;
  *"ecs describe-tasks"*"exitCode"*) printf '%s\n' 0 ;;
  *"ecs describe-tasks"*) printf '%s\n' Essential ;;
  *"ecs update-service"*) printf '%s\n' service ;;
  *"ecs wait services-stable"*) ;;
  *) exit 2 ;;
esac
SH
chmod +x "$tmp/bin/aws"

sha=0123456789abcdef0123456789abcdef01234567
deploy="$repo_root/infra/terraform/scripts/deploy.sh"

fail() {
  printf 'FAIL: %s\n' "$1" >&2
  printf -- '--- aws calls ---\n' >&2
  cat "$TEST_AWS_LOG" >&2 || true
  exit 1
}

# Args: label env mode [put-image result]. Sets status and leaves the call log.
run_deploy() {
  local label="$1" env="$2" mode="$3"
  export TEST_AWS_LOG="$tmp/$label.log" TEST_PUT_IMAGE="${4:-ok}"
  : >"$TEST_AWS_LOG"
  if PATH="$tmp/bin:$PATH" MIGRATED_SHA="$sha" GITHUB_ACTIONS=true \
    bash "$deploy" "$env" "$sha" "$mode" >"$tmp/$label.out" 2>&1; then
    status=0
  else
    status=$?
  fi
}

first_line() {
  grep -n -- "$1" "$TEST_AWS_LOG" | head -n 1 | cut -d: -f1
}

# Production: each deployed image gets production-<sha> before ECS changes.
run_deploy production production --skip-migrate
((status == 0)) || fail "production deploy failed: $(cat "$tmp/production.out")"
for pair in "backend:$sha" "litellm:$sha" "frontend:$sha-production"; do
  repo="${pair%%:*}"
  grep -q -- "ecr batch-get-image --repository-name skynet/$repo --image-ids imageTag=${pair#*:}" "$TEST_AWS_LOG" ||
    fail "production deploy did not read skynet/$pair"
  grep -q -- "ecr put-image --repository-name skynet/$repo --image-tag production-$sha " "$TEST_AWS_LOG" ||
    fail "production deploy did not tag skynet/$repo with production-$sha"
done
last_put="$(grep -n -- "ecr put-image" "$TEST_AWS_LOG" | tail -n 1 | cut -d: -f1)"
first_ecs_write="$(first_line "ecs register-task-definition")"
[[ -n "$first_ecs_write" ]] || fail "production deploy registered no task definition"
((last_put < first_ecs_write)) || fail "production deploy tagged the images after an ECS change"
printf 'ok: production deploy tags each image production-<sha> before ECS changes\n'

# A rollback or a second deploy of the same SHA finds the tag already there.
run_deploy redeploy production --skip-migrate exists
((status == 0)) || fail "production redeploy failed on an existing production tag: $(cat "$tmp/redeploy.out")"
grep -q -- "ecs update-service" "$TEST_AWS_LOG" || fail "production redeploy did not update the service"
printf 'ok: an existing production-<sha> tag on the same image does not stop a redeploy\n'

# An existing production-<sha> tag on another image is a conflict, not a pass.
TEST_EXISTING_DIGEST=bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb run_deploy conflict production --skip-migrate exists
((status != 0)) || fail "production deploy passed although production-<sha> names another image"
if grep -q -- "ecs register-task-definition" "$TEST_AWS_LOG"; then
  fail "production deploy changed ECS after a tag conflict"
fi
printf 'ok: a production-<sha> tag on another image stops the deploy\n'

# A tag failure stops the deploy before any ECS change.
run_deploy denied production --skip-migrate denied
((status != 0)) || fail "production deploy passed although the tag failed"
grep -q -- "cannot add the tag production-$sha" "$tmp/denied.out" || fail "tag failure message is missing"
if grep -q -- "ecs register-task-definition\|ecs update-service\|ecs run-task" "$TEST_AWS_LOG"; then
  fail "production deploy changed ECS after the tag failed"
fi
printf 'ok: a failed production tag stops the deploy before ECS changes\n'

# Staging and the production migrate-only step add no production tag.
run_deploy staging staging --skip-migrate
((status == 0)) || fail "staging deploy failed: $(cat "$tmp/staging.out")"
if grep -q -- "ecr put-image" "$TEST_AWS_LOG"; then
  fail "staging deploy added an image tag"
fi
printf 'ok: staging deploy adds no production tag\n'

run_deploy migrate production --migrate-only
((status == 0)) || fail "production migrate-only failed: $(cat "$tmp/migrate.out")"
if grep -q -- "ecr put-image" "$TEST_AWS_LOG"; then
  fail "production migrate-only added an image tag"
fi
printf 'ok: production migrate-only adds no production tag\n'
