# IAM for the pipeline service account. Every binding is additive (member /
# access entry), so nothing granted outside Terraform is removed.

locals {
  sa_member = "serviceAccount:${google_service_account.pipeline.email}"

  project_roles = toset([
    "roles/bigquery.jobUser",         # load jobs + DML (delete-before-append)
    "roles/bigquery.readSessionUser", # list_rows().to_dataframe() uses the Storage Read API
  ])
}

resource "google_project_iam_member" "pipeline" {
  for_each = local.project_roles

  project = var.project_id
  role    = each.value
  member  = local.sa_member
}

# WRITER = roles/bigquery.dataEditor on the dataset.
resource "google_bigquery_dataset_access" "output_writer" {
  project       = var.project_id
  dataset_id    = google_bigquery_dataset.output.dataset_id
  role          = "WRITER"
  user_by_email = google_service_account.pipeline.email
}

# READER = roles/bigquery.dataViewer on the raw dataset, when it is not the
# output dataset (dev reads prod raw tables, never writes them).
resource "google_bigquery_dataset_access" "source_reader" {
  count = local.separate_source ? 1 : 0

  project       = var.project_id
  dataset_id    = var.source_dataset_id
  role          = "READER"
  user_by_email = google_service_account.pipeline.email
}

resource "google_storage_bucket_iam_member" "models_admin" {
  bucket = google_storage_bucket.models.name
  role   = "roles/storage.objectAdmin"
  member = local.sa_member
}

resource "google_secret_manager_secret_iam_member" "pipeline" {
  for_each = toset(var.secret_ids)

  project   = var.project_id
  secret_id = each.value
  role      = "roles/secretmanager.secretAccessor"
  member    = local.sa_member
}

# Jenkins redeploys the jobs with --service-account, which needs actAs.
resource "google_service_account_iam_member" "deployers" {
  for_each = toset(var.deployer_members)

  service_account_id = google_service_account.pipeline.name
  role               = "roles/iam.serviceAccountUser"
  member             = each.value
}
