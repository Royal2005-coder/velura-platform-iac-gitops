variable "kubeconfig_path" {
  description = "Path to the kubeconfig used to manage KafkaTopic resources"
  type        = string
  default     = "~/.kube/config"
}

variable "namespace" {
  description = "Namespace of the Strimzi Kafka cluster"
  type        = string
  default     = "streaming-data"
}

variable "kafka_cluster" {
  description = "Strimzi Kafka cluster name (strimzi.io/cluster label)"
  type        = string
  default     = "velura-kafka"
}

variable "replication_factor" {
  description = "Replication factor for provisioned topics (3 brokers in production)"
  type        = number
  default     = 3
}

variable "environment" {
  description = "Environment tag applied as a topic config"
  type        = string
  default     = "prod"
}
