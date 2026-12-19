output "topics" {
  description = "Provisioned Kafka topics"
  value = {
    for k, t in kubernetes_manifest.kafka_topic : k => {
      resource    = "${t.manifest.metadata.namespace}/${t.manifest.metadata.name}"
      partitions  = t.manifest.spec.partitions
      replicas    = t.manifest.spec.replicas
      retentionMs = t.manifest.spec.config["retention.ms"]
    }
  }
}
