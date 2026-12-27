#!/usr/bin/env bash
# Write the Swift design constants to SkynetUI's Generated/ folder.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../../.."
python3 scripts/generate_design_tokens.py
