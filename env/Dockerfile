# =============================================================================
# backend-pipeline — nuclearizer
# =============================================================================

FROM ubuntu:24.04

ARG DEBIAN_FRONTEND=noninteractive

# Defaults - production. Override at build time with --build-arg. Mainly use if you want to build an image from a different place/branch
ARG NUCLEARIZER_REPO=https://github.com/cositools/nuclearizer.git
ARG NUCLEARIZER_BRANCH=develop/em

RUN apt-get update && apt-get install -y --no-install-recommends \
        git curl ca-certificates build-essential cmake make \
    && rm -rf /var/lib/apt/lists/*

#  MEGAlib + ROOT install
COPY install-megalib.sh /tmp/install-megalib.sh
RUN chmod +x /tmp/install-megalib.sh && /tmp/install-megalib.sh

# Nuclearizer
ENV NUCLEARIZER=/opt/cositools/nuclearizer
RUN git clone --depth 1 --branch "${NUCLEARIZER_BRANCH}" \
        "${NUCLEARIZER_REPO}" "${NUCLEARIZER}"
RUN bash -c "source /etc/profile.d/megalib.sh \
    && cd ${NUCLEARIZER} \
    && make -j$(nproc)"

# Entrypoint
COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

ENTRYPOINT ["/entrypoint.sh"]
CMD ["--help"]
