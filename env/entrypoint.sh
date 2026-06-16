#!/usr/bin/env bash
# =============================================================================
# backend-pipeline container entrypoint
# =============================================================================

set -eo pipefail

# Source MEGAlib + ROOT environment
source /etc/profile.d/megalib.sh

# run bash or nuclearizer
case "${1:-}" in
    bash|shell)
        exec /bin/bash
        ;;
    *)
        exec nuclearizer "$@"
        ;;
esac
