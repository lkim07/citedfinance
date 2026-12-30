#!/usr/bin/env bash
# Nightly backup (server, Phase 11-4): backup.py inside the app container -> upload the result to S3 backups/
#   sudo ./backup-to-s3.sh          (a systemd timer calls it daily: deploy/systemd/)
# backup.py uses SQLite's online backup, so the app does not stop (decision 056)
# In S3 a lifecycle rule deletes after 35 days. The server disk keeps only the latest 3
set -euo pipefail
cd "$(dirname "$0")"
source ./backup.conf   # BUCKET=... (created once on the server; not in the repository)

docker compose -f compose.prod.yaml exec -T app python backend/scripts/backup.py --keep 3

latest=$(ls -t data/backups/*.tar.gz | head -n 1)
aws s3 cp "$latest" "s3://$BUCKET/backups/$(basename "$latest")" --region us-west-2 --only-show-errors
echo "uploaded $(basename "$latest") ($(du -h "$latest" | cut -f1)) to s3://$BUCKET/backups/"
