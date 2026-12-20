# Push the Vault custody material (root token + Shamir unseal key) and the backup
# S3 credentials into the velura-vault/vault-custody Secret, decrypting the operator
# DPAPI file in memory only. Nothing is written to disk or printed.
param(
  [string]$KubeHost = 'kubernet1@100.88.131.77',
  [string]$KeyFile = (Join-Path $env:USERPROFILE '.ssh\id_ed25519_tailnet')
)
$ErrorActionPreference = 'Continue'
Add-Type -AssemblyName System.Security

$sshArgs = @('-T', '-o', 'ConnectTimeout=15', '-o', 'IdentitiesOnly=yes', '-i', $KeyFile, $KubeHost)
function Remote([string]$cmd) { (& ssh @sshArgs $cmd 2>$null) -join "`n" }
$K = '/usr/local/bin/kubectl'

$dir = Join-Path $env:LOCALAPPDATA 'VeluraVault'
$file = Join-Path $dir 'vault-k3s.dpapi'
if (!(Test-Path $file)) { throw "Custody file not found: $file" }
$state = [Text.Encoding]::UTF8.GetString(
  [Security.Cryptography.ProtectedData]::Unprotect([IO.File]::ReadAllBytes($file), $null, 'CurrentUser')) | ConvertFrom-Json
if (!$state.root_token -or !$state.unseal_keys_b64[0]) { throw 'Invalid custody file' }

$uid = (Remote "$K get namespace velura-vault -o jsonpath={.metadata.uid}").Trim()
if ($LASTEXITCODE -ne 0 -or !$uid -or $uid -ne (Get-Content (Join-Path $dir 'namespace.uid') -Raw).Trim()) {
  throw 'Unexpected Vault namespace'
}

$seaweedSecret = (Remote "$K -n velura-sim get secret bankops-seaweed -o json") | ConvertFrom-Json
$seaweedB64 = $seaweedSecret.data.'config.json'
$seaweed = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($seaweedB64)) | ConvertFrom-Json
$cred = $seaweed.identities[0].credentials[0]
if (!$cred.accessKey -or !$cred.secretKey) { throw 'Missing SeaweedFS credentials' }

function B64([string]$s) { [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($s)) }
$secret = [ordered]@{
  apiVersion = 'v1'
  kind = 'Secret'
  metadata = [ordered]@{ name = 'vault-custody'; namespace = 'velura-vault'; labels = @{ 'app.kubernetes.io/part-of' = 'velura-data-platform' } }
  type = 'Opaque'
  data = [ordered]@{
    VAULT_TOKEN = B64 $state.root_token
    VAULT_UNSEAL_KEY = B64 $state.unseal_keys_b64[0]
    S3_ACCESS_KEY = B64 $cred.accessKey
    S3_SECRET_KEY = B64 $cred.secretKey
  }
}
$json = $secret | ConvertTo-Json -Depth 8 -Compress
$payload = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($json))
$payload | & ssh @sshArgs "base64 -d | $K apply -f - 2>/dev/null"
if ($LASTEXITCODE -ne 0) { throw 'Secret apply failed' }
Write-Output 'applied velura-vault/vault-custody'
