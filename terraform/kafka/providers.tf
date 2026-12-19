# Kafka topics for the Velura streaming layer (namespace streaming-data).
# Run through scripts/kafka-topics-apply.sh, which port-forwards the Strimzi
# bootstrap service to localhost:19092 before calling Terraform.
provider "kafka" {
  bootstrap_servers = var.bootstrap_servers
  tls_enabled       = false
  timeout           = 30
}
