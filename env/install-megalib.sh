#!/usr/bin/env bash
# =============================================================================
# install-megalib.sh — MEGAlib install for nuclearizer
# =============================================================================

set -euo pipefail

INSTALL_DIR=/opt/cositools

# Build deps for ROOT + MEGAlib + nuclearizer
apt-get update && apt-get install -y --no-install-recommends \
    cmake make g++ gcc gfortran pkg-config \
    libx11-dev libxpm-dev libxft-dev libxext-dev libxmu-dev \
    libssl-dev libpcre3-dev libglu1-mesa-dev libglew-dev libftgl-dev \
    libfftw3-dev libgsl-dev libblas-dev liblapack-dev \
    libcfitsio-dev libccfits-dev libhdf5-dev \
    libxml2-dev libxerces-c-dev libhealpix-cxx-dev \
    libboost-all-dev libncurses5-dev libbz2-dev zlib1g-dev \
    python3 python3-pip python3-dev python3-venv \
    && rm -rf /var/lib/apt/lists/*

mkdir -p "${INSTALL_DIR}"
cd "${INSTALL_DIR}"

# ROOT
echo "[install-megalib] Cloning cosi-setup"
git clone --depth 1 https://github.com/cositools/cosi-setup.git
cd cosi-setup

echo "[install-megalib] Building ROOT"
# Limit parallel compile jobs so memory dont explode
bash build-root.sh --maxthreads=4

# find 'root_v*' directories
ROOT_DIR=$(find "${INSTALL_DIR}" -maxdepth 3 -type d -name 'root_v*' 2>/dev/null | head -1 || true)
if [ -z "${ROOT_DIR}" ] || [ ! -d "${ROOT_DIR}" ]; then
    echo "ERROR: ROOT install dir not found anywhere under ${INSTALL_DIR}/" >&2
    echo "Searched for 'root_v*' directories. What's there:" >&2
    find "${INSTALL_DIR}" -maxdepth 3 -type d -name 'root*' 2>/dev/null >&2 || true
    exit 1
fi
echo "[install-megalib] ROOT installed at: ${ROOT_DIR}"

source "${ROOT_DIR}/bin/thisroot.sh"

### Geant4
cd "${INSTALL_DIR}"
echo "[install-megalib] Building Geant4"
: > /tmp/cosi-geant4-env.sh
bash "${INSTALL_DIR}/cosi-setup/build-geant4.sh" \
    --maxthreads=4 --cleanup=yes --sourcescript=/tmp/cosi-geant4-env.sh
source /tmp/cosi-geant4-env.sh
GEANT4_DIR="${GEANT4DIR}"
test -x "${GEANT4_DIR}/bin/geant4-config"

set +u
source "${INSTALL_DIR}/cosi-setup/source-geant4.sh" -p="${GEANT4_DIR}"
set -u
while read -r dataset dataset_variable dataset_path; do
    if [ ! -d "${dataset_path}" ]; then
        echo "ERROR: Missing Geant4 dataset ${dataset}: ${dataset_path}" >&2
        exit 1
    fi
done < <("${GEANT4_DIR}/bin/geant4-config" --datasets)

# MEGAlib
cd "${INSTALL_DIR}"
echo "[install-megalib] Cloning MEGAlib"
# Need to confirm branch later, but for now it is develop-cosi
git clone --depth 1 --branch develop-cosi https://github.com/zoglauer/megalib.git
cd megalib

# Use the fixed commit from the Dockerfile
git fetch --depth 1 origin "${MEGALIB_COMMIT}"
git checkout FETCH_HEAD
export MEGALIB="${INSTALL_DIR}/megalib"

echo "[install-megalib] Running MEGAlib configure"
bash configure

echo "[install-megalib] Building MEGAlib..."
# select a subset of the tools we interested to speed up the make
make -j4 link glo geo spe rev siv res mim fre cos
test -x "${MEGALIB}/bin/cosima"

cat > /etc/profile.d/megalib.sh <<EOF
export ROOTSYS="${ROOT_DIR}"
# ROOT's thisroot.sh self-locates via \$BASH_ARGV[0]/\$0 and falls back to
# requiring \$PWD == \$ROOTSYS. When sourced from another script (this one),
# its self-detection breaks, so cd into \$ROOTSYS, source, then cd back.
__megalib_old_pwd="\$PWD"
cd "\${ROOTSYS}" && source "./bin/thisroot.sh"
cd "\${__megalib_old_pwd}"
unset __megalib_old_pwd

source "${INSTALL_DIR}/cosi-setup/source-geant4.sh" -p="${GEANT4_DIR}"
export MEGALIB="${INSTALL_DIR}/megalib"
source "${INSTALL_DIR}/cosi-setup/source-megalib.sh" -p="\${MEGALIB}"
EOF

ln -sf /etc/profile.d/megalib.sh "${MEGALIB}/bin/source-megalib.sh"
rm /tmp/cosi-geant4-env.sh
bash -c 'source /etc/profile.d/megalib.sh && cosima -h'

echo "[install-megalib] Done."
echo "  ROOT    : ${ROOT_DIR}"
echo "  Geant4 : ${GEANT4_DIR}"
echo "  MEGAlib : ${INSTALL_DIR}/megalib"
echo "  ENV hook: /etc/profile.d/megalib.sh"
