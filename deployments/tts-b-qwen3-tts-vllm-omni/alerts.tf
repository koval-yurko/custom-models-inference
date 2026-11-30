# Created by infra/core/notifications.tf. Apply core first.
data "google_monitoring_notification_channel" "slack" {
  project      = var.project_id
  display_name = "models-slack"
}

# Slack messages for scale up (ready) and scale down. See infra/README.md, section "Scale notifications (Slack)".
# The filter watches a Vertex AI endpoint, so the alerts exist only when vertex is in local.platforms.
# Modal: no Slack message yet. The stock vLLM-Omni server does not post to Slack (the STT-A engine does it itself).
module "scale_alerts" {
  source = "../../infra/modules/scale-alerts"
  count  = contains(local.platforms, "vertex") ? 1 : 0

  project_id      = var.project_id
  title           = "TTS-B Qwen3-TTS (vLLM-Omni)"
  resource_filter = "resource.type=\"aiplatform.googleapis.com/Endpoint\" AND resource.labels.endpoint_id=\"${module.model.vertex_endpoint_id}\""
  # The vLLM API server writes this line when it is ready.
  ready_text           = "Application startup complete."
  notification_channel = data.google_monitoring_notification_channel.slack.name
}
