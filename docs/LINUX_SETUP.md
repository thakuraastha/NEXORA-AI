# Ubuntu/Linux setup

These commands target a fresh Ubuntu 24.04+ machine. Use `arm64` instead of `amd64` for Linux on ARM. They are setup instructions, not a claim that a Linux host was provisioned during the macOS verification.

## Python and the project

Install Python through uv when the distribution does not package Python 3.13. Review installers before running them. The [uv Python guide](https://docs.astral.sh/uv/guides/install-python/) describes managed interpreter installation.

```bash
sudo apt-get update
sudo apt-get install -y ca-certificates curl git
mkdir -p data/install
curl -LsSf https://astral.sh/uv/install.sh -o data/install/uv-install.sh
sh data/install/uv-install.sh
export PATH="$HOME/.local/bin:$PATH"
uv python install 3.13
PYTHON="$(uv python find 3.13)" bash scripts/setup.sh
```

`setup.sh` creates the virtualenv, installs pinned dependencies, generates a private admin token without overwriting an existing `.env`, and initializes SQLite.

## Docker Engine

Use Docker's [Ubuntu package repository instructions](https://docs.docker.com/engine/install/ubuntu/) if conflicting distribution Docker/containerd packages already exist. On a fresh host:

```bash
sudo install -m 0755 -d /etc/apt/keyrings
sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
sudo chmod a+r /etc/apt/keyrings/docker.asc
. /etc/os-release
printf 'deb [arch=%s signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu %s stable\n' "$(dpkg --print-architecture)" "$VERSION_CODENAME" | sudo tee /etc/apt/sources.list.d/docker.list > /dev/null
sudo apt-get update
sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
sudo systemctl enable --now docker
sudo usermod -aG docker "$USER"
```

Log out and back in before using Docker as your ordinary user. Docker-group membership provides powerful host access; use a dedicated development/runner machine.

## Kubernetes tools and Ollama

The following tools are pinned to versions used on the verified Mac. Minikube's [installation guide](https://minikube.sigs.k8s.io/docs/start/) lists other architectures.

```bash
NEXORA_ARCH=amd64
curl -fL "https://dl.k8s.io/release/v1.37.1/bin/linux/$NEXORA_ARCH/kubectl" -o data/install/kubectl
curl -fL "https://github.com/kubernetes/minikube/releases/download/v1.39.0/minikube-linux-$NEXORA_ARCH" -o data/install/minikube
curl -fL "https://get.helm.sh/helm-v4.3.1-linux-$NEXORA_ARCH.tar.gz" -o data/install/helm.tar.gz
tar -xzf data/install/helm.tar.gz -C data/install
sudo install -m 0755 data/install/kubectl /usr/local/bin/kubectl
sudo install -m 0755 data/install/minikube /usr/local/bin/minikube
sudo install -m 0755 "data/install/linux-$NEXORA_ARCH/helm" /usr/local/bin/helm
curl -fsSL https://ollama.com/install.sh -o data/install/ollama-install.sh
sh data/install/ollama-install.sh
ollama pull codellama:latest
```

Use the root README for Minikube bootstrap, restricted kubeconfigs, Helm chart version, RAG ingestion and the demonstration. On Linux use the native Docker Engine instead of Colima. No macOS profile paths are required for Linux. Set `.env` endpoints to whichever localhost ports you forward.
