#!/usr/bin/env bash
# Check the AWS setup without an AWS account: format, types, and the tests in tests/ against pretend AWS.
set -euo pipefail
cd "$(dirname "$0")"
tofu fmt -check -recursive
for d in state .; do
  tofu -chdir="$d" init -backend=false -input=false >/dev/null
  tofu -chdir="$d" validate
done
AWS_REGION=ap-south-1 tofu test
