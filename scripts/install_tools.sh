#!/usr/bin/env bash
set -euo pipefail

# Non-root static CLI installer into ~/.local/bin with SHA-256 verification.
# Uses direct release URLs and GitHub web redirects (never api.github.com).

BIN_DIR="${VELURA_BIN_DIR:-$HOME/.local/bin}"
mkdir -p "$BIN_DIR"

uname_arch="$(uname -m)"
case "$uname_arch" in
  x86_64)
    ARCH_AMD="amd64"
    TRIVY_ARCH="64bit"
    ;;
  aarch64|arm64)
    ARCH_AMD="arm64"
    TRIVY_ARCH="ARM64"
    ;;
  *)
    echo "Unsupported architecture: $uname_arch" >&2
    exit 1
    ;;
esac

TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TMP_DIR"' EXIT

fetch() {
  curl -fsSL --retry 5 --retry-delay 2 --retry-all-errors "$@"
}

resolve_github_latest_tag() {
  local repo="$1"
  local url
  url="$(curl -fsSLI --retry 5 --retry-delay 2 -o /dev/null -w '%{url_effective}' "https://github.com/${repo}/releases/latest")"
  case "$url" in
    https://github.com/"${repo}"/releases/tag/*)
      local tag="${url#https://github.com/${repo}/releases/tag/}"
      case "$tag" in
        *[!0-9A-Za-z._-]*|*..*|'')
          echo "Unexpected release tag for ${repo}: ${tag}" >&2
          return 1
          ;;
      esac
      echo "$tag"
      ;;
    *)
      echo "Unexpected release URL for ${repo}: ${url}" >&2
      return 1
      ;;
  esac
}

verify_sha256_from_list() {
  local file_path="$1"
  local asset_name="$2"
  local checksum_file="$3"
  local expected
  expected="$(awk -v name="$asset_name" '$2 == name || $2 == ("*" name) {print $1; exit}' "$checksum_file")"
  if [[ -z "$expected" ]]; then
    echo "Checksum entry for ${asset_name} not found in ${checksum_file}" >&2
    return 1
  fi
  echo "${expected}  ${file_path}" | sha256sum -c -
}

install_terraform() {
  local ver="${TERRAFORM_VERSION:-1.17.3}"
  local asset="terraform_${ver}_linux_${ARCH_AMD}.zip"
  local base_url="https://releases.hashicorp.com/terraform/${ver}"
  fetch "${base_url}/terraform_${ver}_SHA256SUMS" -o "$TMP_DIR/tf_sums"
  fetch "${base_url}/${asset}" -o "$TMP_DIR/${asset}"
  verify_sha256_from_list "$TMP_DIR/${asset}" "$asset" "$TMP_DIR/tf_sums"
  python3 -c "import zipfile, sys; zipfile.ZipFile(sys.argv[1]).extract('terraform', sys.argv[2])" "$TMP_DIR/${asset}" "$BIN_DIR"
  chmod +x "$BIN_DIR/terraform"
  echo "[ok] terraform: $("$BIN_DIR/terraform" version | head -n1)"
}

install_kubeconform() {
  local tag="${KUBECONFORM_TAG:-$(resolve_github_latest_tag yannh/kubeconform)}"
  local asset="kubeconform-linux-${ARCH_AMD}.tar.gz"
  local base_url="https://github.com/yannh/kubeconform/releases/download/${tag}"
  fetch "${base_url}/CHECKSUMS" -o "$TMP_DIR/kc_sums"
  fetch "${base_url}/${asset}" -o "$TMP_DIR/${asset}"
  verify_sha256_from_list "$TMP_DIR/${asset}" "$asset" "$TMP_DIR/kc_sums"
  tar -xzf "$TMP_DIR/${asset}" -C "$BIN_DIR" kubeconform
  chmod +x "$BIN_DIR/kubeconform"
  echo "[ok] kubeconform: $("$BIN_DIR/kubeconform" -v)"
}

install_databricks() {
  local tag="${DATABRICKS_TAG:-$(resolve_github_latest_tag databricks/cli)}"
  local ver="${tag#v}"
  local asset="databricks_cli_${ver}_linux_${ARCH_AMD}.tar.gz"
  local base_url="https://github.com/databricks/cli/releases/download/${tag}"
  fetch "${base_url}/databricks_cli_${ver}_SHA256SUMS" -o "$TMP_DIR/db_sums"
  fetch "${base_url}/${asset}" -o "$TMP_DIR/${asset}"
  verify_sha256_from_list "$TMP_DIR/${asset}" "$asset" "$TMP_DIR/db_sums"
  tar -xzf "$TMP_DIR/${asset}" -C "$BIN_DIR" databricks
  chmod +x "$BIN_DIR/databricks"
  echo "[ok] databricks: $("$BIN_DIR/databricks" --version)"
}

install_cosign() {
  local tag="${COSIGN_TAG:-$(resolve_github_latest_tag sigstore/cosign)}"
  local asset="cosign-linux-${ARCH_AMD}"
  local base_url="https://github.com/sigstore/cosign/releases/download/${tag}"
  fetch "${base_url}/cosign_checksums.txt" -o "$TMP_DIR/cosign_sums"
  fetch "${base_url}/${asset}" -o "$TMP_DIR/${asset}"
  verify_sha256_from_list "$TMP_DIR/${asset}" "$asset" "$TMP_DIR/cosign_sums"
  install -m 0755 "$TMP_DIR/${asset}" "$BIN_DIR/cosign"
  echo "[ok] cosign: $("$BIN_DIR/cosign" version 2>&1 | grep -E 'GitVersion|cosign' | head -n1 || true)"
}

install_trivy() {
  local tag="${TRIVY_TAG:-$(resolve_github_latest_tag aquasecurity/trivy)}"
  local ver="${tag#v}"
  local asset="trivy_${ver}_Linux-${TRIVY_ARCH}.tar.gz"
  local base_url="https://github.com/aquasecurity/trivy/releases/download/${tag}"
  fetch "${base_url}/trivy_${ver}_checksums.txt" -o "$TMP_DIR/trivy_sums"
  fetch "${base_url}/${asset}" -o "$TMP_DIR/${asset}"
  verify_sha256_from_list "$TMP_DIR/${asset}" "$asset" "$TMP_DIR/trivy_sums"
  tar -xzf "$TMP_DIR/${asset}" -C "$BIN_DIR" trivy
  chmod +x "$BIN_DIR/trivy"
  echo "[ok] trivy: $("$BIN_DIR/trivy" --version | head -n1)"
}

install_syft() {
  local tag="${SYFT_TAG:-$(resolve_github_latest_tag anchore/syft)}"
  local ver="${tag#v}"
  local asset="syft_${ver}_linux_${ARCH_AMD}.tar.gz"
  local base_url="https://github.com/anchore/syft/releases/download/${tag}"
  fetch "${base_url}/syft_${ver}_checksums.txt" -o "$TMP_DIR/syft_sums"
  fetch "${base_url}/${asset}" -o "$TMP_DIR/${asset}"
  verify_sha256_from_list "$TMP_DIR/${asset}" "$asset" "$TMP_DIR/syft_sums"
  tar -xzf "$TMP_DIR/${asset}" -C "$BIN_DIR" syft
  chmod +x "$BIN_DIR/syft"
  echo "[ok] syft: $("$BIN_DIR/syft" --version)"
}

install_flux() {
  local tag="${FLUX_TAG:-$(resolve_github_latest_tag fluxcd/flux2)}"
  local ver="${tag#v}"
  local asset="flux_${ver}_linux_${ARCH_AMD}.tar.gz"
  local base_url="https://github.com/fluxcd/flux2/releases/download/${tag}"
  fetch "${base_url}/flux_${ver}_checksums.txt" -o "$TMP_DIR/flux_sums"
  fetch "${base_url}/${asset}" -o "$TMP_DIR/${asset}"
  verify_sha256_from_list "$TMP_DIR/${asset}" "$asset" "$TMP_DIR/flux_sums"
  tar -xzf "$TMP_DIR/${asset}" -C "$BIN_DIR" flux
  chmod +x "$BIN_DIR/flux"
  echo "[ok] flux: $("$BIN_DIR/flux" --version)"
}

install_helm() {
  local tag="${HELM_TAG:-$(resolve_github_latest_tag helm/helm)}"
  local asset="helm-${tag}-linux-${ARCH_AMD}.tar.gz"
  local url="https://get.helm.sh/${asset}"
  fetch "${url}.sha256sum" -o "$TMP_DIR/helm_sums"
  fetch "${url}" -o "$TMP_DIR/${asset}"
  verify_sha256_from_list "$TMP_DIR/${asset}" "$asset" "$TMP_DIR/helm_sums"
  tar -xzf "$TMP_DIR/${asset}" -C "$TMP_DIR" "linux-${ARCH_AMD}/helm"
  install -m 0755 "$TMP_DIR/linux-${ARCH_AMD}/helm" "$BIN_DIR/helm"
  echo "[ok] helm: $("$BIN_DIR/helm" version --short)"
}

TOOLS=("$@")
if [[ ${#TOOLS[@]} -eq 0 ]]; then
  TOOLS=(terraform kubeconform databricks cosign trivy syft helm flux)
fi

for tool in "${TOOLS[@]}"; do
  case "$tool" in
    terraform) install_terraform ;;
    kubeconform) install_kubeconform ;;
    databricks) install_databricks ;;
    cosign) install_cosign ;;
    trivy) install_trivy ;;
    syft) install_syft ;;
    helm) install_helm ;;
    flux) install_flux ;;
    *)
      echo "Unknown tool: $tool" >&2
      exit 1
      ;;
  esac
done

echo "All requested tools installed in ${BIN_DIR}."
