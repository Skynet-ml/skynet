#!/usr/bin/env bash
# Write the String Catalog of the app to ios/App/Generated/.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../../.."
python3 scripts/generate_i18n.py
