# =============================================================================
# backend-pipeline — nuclearizer
# =============================================================================

FROM ubuntu:24.04

ARG DEBIAN_FRONTEND=noninteractive

# Defaults - production. Override at build time with --build-arg. Mainly use if you want to build an image from a different place/branch
ARG NUCLEARIZER_REPO=https://github.com/cositools/nuclearizer.git

# Pin Nuclearizer to a tag
ARG NUCLEARIZER_BRANCH=v1.0.1

RUN apt-get update && apt-get install -y --no-install-recommends \
        git curl ca-certificates build-essential cmake make \
        libgif-dev liblz4-dev liblzma-dev libzstd-dev \
    && rm -rf /var/lib/apt/lists/*

#  MEGAlib + ROOT install

# Pin MEGAlib to a commit that work with Nuclearizer v1.0.1
ARG MEGALIB_COMMIT=906cd47428f7fd02df4564b5e61e46cb2949c89f
COPY install-megalib.sh /tmp/install-megalib.sh
RUN echo "Building MEGAlib at commit: ${MEGALIB_COMMIT}" && \
    chmod +x /tmp/install-megalib.sh && /tmp/install-megalib.sh

# Nuclearizer
ARG NUCLEARIZER_COMMIT=""
ENV NUCLEARIZER=/opt/cositools/nuclearizer
RUN echo "Building nuclearizer at commit hint: ${NUCLEARIZER_COMMIT}" && \
    git clone --depth 1 --branch "${NUCLEARIZER_BRANCH}" \
        "${NUCLEARIZER_REPO}" "${NUCLEARIZER}"
RUN bash -c "source /etc/profile.d/megalib.sh \
    && cd ${NUCLEARIZER} \
    && make -j$(nproc)"

# Entrypoint
COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

ENTRYPOINT ["/entrypoint.sh"]
CMD ["--help"]
