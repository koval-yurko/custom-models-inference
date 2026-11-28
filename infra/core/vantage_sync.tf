# Runpod costs in the FinOps tool Vantage. Vantage has no native Runpod integration, so Cloud Scheduler starts the
# job vantage-sync once a day. It reads the Runpod billing API and uploads the costs of the month as a FOCUS CSV to
# the Vantage Custom Provider "Runpod" (vantage_sync.py). Design: docs/research/12-runpod-in-vantage.md.
# Another provider needs one more source in vantage_sync.py, its secret, 1 IAM member and 2 env blocks here.
# Cost: 1 short job run per day (1 vCPU, a few seconds), close to 0 USD per month.

resource "google_secret_manager_secret" "vantage_api_token" {
  project   = var.project_id
  secret_id = "vantage-api-token"

  replication {
    auto {}
  }

  depends_on = [google_project_service.apis]
}

# Write-only, as runpod-api-key (provider_keys.tf). To rotate it, change VANTAGE_API_TOKEN in .env, run
# scripts/hcp-sync.py and raise secret_data_wo_version.
resource "google_secret_manager_secret_version" "vantage_api_token" {
  secret                 = google_secret_manager_secret.vantage_api_token.id
  secret_data_wo         = var.vantage_api_token
  secret_data_wo_version = 1
}

resource "google_storage_bucket" "vantage_sync" {
  project                     = var.project_id
  name                        = "${var.project_id}-vantage-sync"
  location                    = var.region
  uniform_bucket_level_access = true
  # No force_destroy: state/runpod.json keeps the names of deleted Runpod resources, and no run can make them again.

  depends_on = [google_project_service.apis]
}

resource "google_service_account" "vantage_sync" {
  project      = var.project_id
  account_id   = "vantage-sync"
  display_name = "Cloud Run job vantage-sync and its scheduler"

  depends_on = [google_project_service.apis]
}

resource "google_storage_bucket_iam_member" "vantage_sync" {
  bucket = google_storage_bucket.vantage_sync.name
  role   = "roles/storage.objectAdmin"
  member = "serviceAccount:${google_service_account.vantage_sync.email}"

  lifecycle {
    replace_triggered_by = [google_storage_bucket.vantage_sync]
  }
}

resource "google_secret_manager_secret_iam_member" "vantage_sync" {
  for_each = {
    RUNPOD_API_KEY    = google_secret_manager_secret.runpod_api_key.secret_id
    VANTAGE_API_TOKEN = google_secret_manager_secret.vantage_api_token.secret_id
  }

  project   = var.project_id
  secret_id = each.value
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.vantage_sync.email}"
}

resource "google_cloud_run_v2_job" "vantage_sync" {
  project             = var.project_id
  location            = var.region
  name                = "vantage-sync"
  deletion_protection = false

  template {
    task_count = 1

    template {
      service_account = google_service_account.vantage_sync.email
      timeout         = "300s"
      max_retries     = 1 # a run uploads the whole month again, so a retry does not double the costs

      containers {
        # Stock Python through the Docker Hub proxy repo (no build, no Docker Hub pull limit), as scale-watch.
        image   = "${var.region}-docker.pkg.dev/${var.project_id}/${google_artifact_registry_repository.dockerhub.repository_id}/library/python:3.13.9-slim"
        command = ["python3"]
        args    = ["-u", "-c", file("${path.module}/vantage_sync.py")]

        resources {
          limits = { cpu = "1", memory = "512Mi" }
        }

        env {
          name  = "STATE_BUCKET"
          value = google_storage_bucket.vantage_sync.name
        }

        # The integration token only names the Custom Provider. It gives no access without the API token.
        env {
          name  = "VANTAGE_INTEGRATION_RUNPOD"
          value = var.vantage_integration_runpod
        }

        # Static blocks: a dynamic block over the IAM members made the provider fail at apply (scale_watch.tf).
        env {
          name = "VANTAGE_API_TOKEN"
          value_source {
            secret_key_ref {
              secret  = google_secret_manager_secret.vantage_api_token.secret_id
              version = "latest"
            }
          }
        }

        env {
          name = "RUNPOD_API_KEY"
          value_source {
            secret_key_ref {
              secret  = google_secret_manager_secret.runpod_api_key.secret_id
              version = "latest"
            }
          }
        }
      }
    }
  }

  depends_on = [
    google_secret_manager_secret_version.runpod_api_key,
    google_secret_manager_secret_version.vantage_api_token,
    google_secret_manager_secret_iam_member.vantage_sync,
  ]
}

resource "google_cloud_run_v2_job_iam_member" "vantage_sync" {
  project  = var.project_id
  location = var.region
  name     = google_cloud_run_v2_job.vantage_sync.name
  role     = "roles/run.invoker" # includes run.jobs.run
  member   = "serviceAccount:${google_service_account.vantage_sync.email}"
}

resource "google_cloud_scheduler_job" "vantage_sync" {
  project          = var.project_id
  region           = var.region
  name             = "vantage-sync"
  schedule         = "0 6 * * *"
  time_zone        = "Etc/UTC"
  attempt_deadline = "60s"

  # No retry_config: the default is 0 retries, and the API returns no block for it (a block here drifts on every plan).

  http_target {
    http_method = "POST"
    uri         = "https://run.googleapis.com/v2/projects/${var.project_id}/locations/${var.region}/jobs/${google_cloud_run_v2_job.vantage_sync.name}:run"

    oauth_token {
      service_account_email = google_service_account.vantage_sync.email
      scope                 = "https://www.googleapis.com/auth/cloud-platform"
    }
  }

  depends_on = [google_cloud_run_v2_job_iam_member.vantage_sync]
}
