locals {
  topics = {
    "velura.bank.transactions" = {
      partitions = 6
      retention  = "604800000" # 7 days
      cleanup    = "delete"
    }
    "velura.bank.transactions.enriched" = {
      partitions = 6
      retention  = "604800000"
      cleanup    = "delete"
    }
    "velura.fraud.alerts" = {
      partitions = 3
      retention  = "2592000000" # 30 days
      cleanup    = "delete"
    }
    "velura.fraud.cases" = {
      partitions = 3
      retention  = "2592000000"
      cleanup    = "delete"
    }
    "velura.feast.online-push" = {
      partitions = 3
      retention  = "86400000" # 1 day
      cleanup    = "delete"
    }
    "velura.app.events" = {
      partitions = 6
      retention  = "259200000" # 3 days
      cleanup    = "delete"
    }
    "velura.ato.alerts.cep" = {
      partitions = 3
      retention  = "604800000"
      cleanup    = "delete"
    }
    "velura.dlq" = {
      partitions = 3
      retention  = "1209600000" # 14 days
      cleanup    = "delete"
    }
  }
}

resource "kubernetes_manifest" "kafka_topic" {
  for_each = local.topics

  manifest = {
    apiVersion = "kafka.strimzi.io/v1beta2"
    kind       = "KafkaTopic"
    metadata = {
      name      = replace(each.key, ".", "-")
      namespace = var.namespace
      labels = {
        "strimzi.io/cluster"    = var.kafka_cluster
        "velura.io/environment" = var.environment
      }
    }
    spec = {
      topicName  = each.key
      partitions = each.value.partitions
      replicas   = var.replication_factor
      config = {
        "retention.ms"        = each.value.retention
        "cleanup.policy"      = each.value.cleanup
        "min.insync.replicas" = "2"
        "segment.bytes"       = "268435456"
        "compression.type"    = "producer"
      }
    }
  }
}
