FROM ghcr.io/actions/actions-runner@sha256:c42d2486c3e48af611257202bf1616cceaa916d5b56d5a1c84a5a138d206e84f
USER root
RUN apt-get update && apt-get install -y --no-install-recommends python3 python3-yaml gh git curl \
    && rm -rf /var/lib/apt/lists/*
RUN cd /usr/local/bin && curl -fsSL --retry 3 https://dl.k8s.io/release/v1.36.4/bin/linux/amd64/kubectl -o kubectl \
    && echo "$(curl -fsSL https://dl.k8s.io/release/v1.36.4/bin/linux/amd64/kubectl.sha256)  kubectl" | sha256sum -c - && chmod 755 kubectl
USER runner
WORKDIR /home/runner
