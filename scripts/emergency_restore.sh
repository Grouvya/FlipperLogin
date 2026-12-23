#!/usr/bin/env bash
# Emergency recovery script: cleanly removes Flipper Login from all Ubuntu PAM files.
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

if [[ "${EUID}" -ne 0 ]]; then
    echo "Re-running with sudo..."
    exec sudo bash "$0" "$@"
fi

python3 "${PROJECT_DIR}/flipper_login/helper.py" restore-all
echo "Done. Ubuntu default password login has been restored."
