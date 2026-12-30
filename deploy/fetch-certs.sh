#!/usr/bin/env bash
# Pull the Cloudflare Origin certificate and key from Parameter Store (/citedfinance-tls) into certs/ (on the server, Phase 11-4)
#   sudo ./fetch-certs.sh
set -euo pipefail
umask 077   # new files and folders are readable and writable by root only

mkdir -p certs
aws ssm get-parameter --name /citedfinance-tls/origin-cert --region us-west-2 \
  --query Parameter.Value --output text > certs/origin.pem
aws ssm get-parameter --name /citedfinance-tls/origin-key --with-decryption --region us-west-2 \
  --query Parameter.Value --output text > certs/origin.key

head -n 1 certs/origin.pem
echo "wrote certs/origin.pem and certs/origin.key"