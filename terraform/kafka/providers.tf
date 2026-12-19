# Kafka topics for the Velura streaming layer (namespace streaming-data).
# Topics are provisioned as Strimzi KafkaTopic custom resources; the Strimzi
# Topic Operator (Entity Operator in the velura-kafka cluster) reconciles them
# into real Kafka topics with the requested partitions/replication/config.
# Run through scripts/kafka-topics-apply.sh (or terraform apply here with a
# kubeconfig that can manage resources in namespace streaming-data).
provider "kubernetes" {
  config_path = var.kubeconfig_path
}
