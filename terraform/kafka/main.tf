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

resource "kafka_topic" "velura" {
  for_each = local.topics

  name               = each.key
  partitions         = each.value.partitions
  replication_factor = var.replication_factor

  config = {
    "retention.ms"        = each.value.retention
    "cleanup.policy"      = each.value.cleanup
    "min.insync.replicas" = "2"
    "segment.bytes"       = "268435456"
    "compression.type"    = "producer"
    "env"                 = var.environment
  }
}
