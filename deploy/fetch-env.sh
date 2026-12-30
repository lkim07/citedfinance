#!/usr/bin/env bash
# Read the /citedfinance/* values in Parameter Store and write .env (run on the server, Phase 11-4)
#   ./fetch-env.sh            -> .env in the current folder
# Secrets are in neither the repository nor the image. They live only briefly in .env on the server disk (admin-readable only)
set -euo pipefail
umask 077   # new files are readable and writable by the owner only

aws ssm get-parameters-by-path \
  --path /citedfinance --with-decryption --region us-west-2 \
  --query "Parameters[].[Name,Value]" --output text \
  | sed -e 's#^/citedfinance/##' -e 's#\t#=#' > .env.new

mv .env.new .env
echo "wrote .env with $(wc -l < .env) settings: $(cut -d= -f1 .env | paste -sd' ')"
