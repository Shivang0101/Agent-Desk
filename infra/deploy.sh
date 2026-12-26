#!/usr/bin/env bash
# Put out a new version: roles and migrations first, then the services, then make sure it is really live.
# GitHub Actions runs this after pushing the images; you can run it yourself with the same variables set
# (tofu output github_settings).
#
#   ./deploy.sh <image tag>          deploy
#   ./deploy.sh <image tag> <task>   run one task only, e.g. create-workspace
#   ./deploy.sh stop                 stop all services (the database and cache keep costing money)
set -euo pipefail
: "${APP:?}" "${REGISTRY:?}" "${SUBNETS:?}" "${TASK_FIREWALL:?}" "${PUBLIC_ADDRESS:?}"
SERVICES=(guard api worker console)

# Copy a service's newest settings, put the new image in, and save that as its next version.
# Settings changed by `tofu apply` are picked up here, because that also saves a new version.
new_version() { # name
  local image="$REGISTRY/$APP/backend:$TAG"
  [ "$1" = console ] && image="$REGISTRY/$APP/console:$TAG"
  aws ecs describe-task-definition --task-definition "$APP-$1" --query taskDefinition --output json |
    jq --arg image "$image" '.containerDefinitions[0].image = $image
      | del(.taskDefinitionArn, .revision, .status, .requiresAttributes, .compatibilities, .registeredAt, .registeredBy)' |
    aws ecs register-task-definition --cli-input-json file:///dev/stdin --query taskDefinition.taskDefinitionArn --output text
}

run_task() { # name
  echo "running $1"
  local version task code why
  version=$(new_version "$1")
  task=$(aws ecs run-task --cluster "$APP" --task-definition "$version" --launch-type FARGATE --query 'tasks[0].taskArn' --output text \
    --network-configuration "awsvpcConfiguration={subnets=[$SUBNETS],securityGroups=[$TASK_FIREWALL],assignPublicIp=$PUBLIC_ADDRESS}")
  [ "$task" != None ] || { echo "AWS could not start $1 just now. Usually there is no free capacity: try again in a few minutes" >&2; exit 1; }
  aws ecs wait tasks-stopped --cluster "$APP" --tasks "$task"
  code=$(aws ecs describe-tasks --cluster "$APP" --tasks "$task" --query 'tasks[0].containers[0].exitCode' --output text)
  if [ "$code" != 0 ]; then
    why=$(aws ecs describe-tasks --cluster "$APP" --tasks "$task" --query 'tasks[0].stoppedReason' --output text)
    echo "$1 failed (exit code $code: $why). Its log is in CloudWatch, group /ecs/$APP-$1" >&2
    exit 1
  fi
}

if [ "${1:-}" = stop ]; then
  for s in "${SERVICES[@]}"; do aws ecs update-service --cluster "$APP" --service "$s" --desired-count 0 --query service.serviceName --output text; done
  exit
fi

TAG=${1:?which image tag?}
if [ -n "${2:-}" ]; then
  run_task "$2"
  echo "done; anything it printed is in CloudWatch, group /ecs/$APP-$2"
  exit
fi

run_task database-roles
run_task migrate # the old version is still running now, so a migration must not break it (docs/deploy.md)

declare -A wanted
for s in "${SERVICES[@]}"; do
  wanted[$s]=$(new_version "$s")
  aws ecs update-service --cluster "$APP" --service "$s" --task-definition "${wanted[$s]}" --desired-count 1 --query service.serviceName --output text
done
aws ecs wait services-stable --cluster "$APP" --services "${SERVICES[@]}"

# "Stable" can also mean ECS gave up and went back to the old version. Check.
for s in "${SERVICES[@]}"; do
  now=$(aws ecs describe-services --cluster "$APP" --services "$s" --query 'services[0].taskDefinition' --output text)
  if [ "$now" != "${wanted[$s]}" ]; then
    echo "$s did not become healthy, and went back to the version before. Its log: /ecs/$APP-$s" >&2
    exit 1
  fi
done
echo "version $TAG is live"
