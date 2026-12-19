variable "bootstrap_servers" {
  description = "Kafka bootstrap servers (local port-forward to velura-kafka-kafka-bootstrap:9092)"
  type        = list(string)
  default     = ["127.0.0.1:19092"]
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
