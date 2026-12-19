output "topics" {
  description = "Provisioned Kafka topics"
  value       = { for k, t in kafka_topic.velura : k => { partitions = t.partitions, replication_factor = t.replication_factor } }
}
