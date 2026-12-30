# Jenkins CI/CD Setup for NBA ML Project

How to run Jenkins locally so that it tests, builds and deploys the pipeline to Cloud Run.

## What the pipeline does

The root [Jenkinsfile](../Jenkinsfile) runs these stages:

| Stage | What it does |
|---|---|
| Initialize & Auth | Copies the `gcp-config-sh` credential to `scripts/gcp_config.sh`, then logs in to GCP with the `gcp-service-account-key` credential |
| Setup Python | Bootstraps uv, then runs `uv sync --locked` to install from `uv.lock` (fails if the lockfile is out of date) |
| Quality Check | `flake8` (non-blocking) |
| Unit Tests | `pytest tests/` |
| Deploy & Create Job | `scripts/deploy_<env>.sh` (Cloud Build to Artifact Registry), then `scripts/create_cloud_run_job_<env>.sh` |
| Smoke Test | `scripts/run_cloud_job_<env>.sh` executes the Cloud Run Job, waits for it to end (about 8 minutes) and prints its logs. The build fails if the run fails |

Branch to environment mapping:

| Branch | Environment | Deploys? |
|---|---|---|
| `master` / `main` | `production` | Yes |
| `dev`, `hotfix-*`, `feature/*` | `develop` | Yes |
| anything else | `develop` | No (tests only) |

> **Warning:** a build on `master` deploys to production and executes the production Cloud Run Job. Always validate on `dev` first.

## 1. Start Jenkins

Jenkins runs in Docker with `docker`, `gcloud` and `python` preinstalled ([jenkins/Jenkins.Dockerfile](../jenkins/Jenkins.Dockerfile)).

```bash
cd jenkins
docker compose up -d --build
```

Open http://localhost:8080. On first start, unlock it with:

```bash
docker exec jenkins cat /var/jenkins_home/secrets/initialAdminPassword
```

Then choose **Install suggested plugins** and create an admin user.

The Jenkinsfile uses `ansiColor`, which is **not** part of the suggested plugins. Without it every build fails in about a second with `Invalid option type "ansiColor"`. Install it before the first build:

```bash
docker exec jenkins jenkins-plugin-cli --plugins ansicolor --plugin-download-directory /var/jenkins_home/plugins
docker restart jenkins
```

(or Manage Jenkins -> Plugins -> Available plugins -> **AnsiColor**, then restart).

The `jenkins_jenkins_home` Docker volume holds jobs and credentials, so they survive container restarts. Do not run `docker compose down -v` unless you want to start over.

## 2. Create the GCP service account key (`gcp-service-account-key`)

Jenkins should authenticate with a dedicated service account, not your user account and not the Cloud Run runtime account. Run these once, as a user with IAM admin rights on the project:

```bash
PROJECT_ID=ml-nba-project            # value of PROJECT_ID in gcp_config.sh
SA_NAME=jenkins-ci
SA_EMAIL=${SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com
RUNTIME_SA=<PROD_SERVICE_ACCOUNT or DEV_SERVICE_ACCOUNT from gcp_config.sh>   # the account the job runs as
BUCKET=<BUCKET_NAME from gcp_config.sh>           # Cloud Build source bucket

# 1. Create the service account
gcloud iam service-accounts create $SA_NAME \
  --project=$PROJECT_ID --display-name="Jenkins CI/CD"

# 2. Grant the project-level roles the scripts need
for ROLE in \
  roles/cloudbuild.builds.editor \
  roles/artifactregistry.writer \
  roles/run.developer \
  roles/logging.viewer \
  roles/serviceusage.serviceUsageConsumer \
  roles/storage.bucketViewer; do
  gcloud projects add-iam-policy-binding $PROJECT_ID \
    --member="serviceAccount:$SA_EMAIL" --role="$ROLE" --condition=None
done

# 3. Allow uploading the build source to the Cloud Build bucket
gcloud storage buckets add-iam-policy-binding gs://$BUCKET \
  --member="serviceAccount:$SA_EMAIL" --role=roles/storage.objectAdmin
gcloud storage buckets add-iam-policy-binding gs://$BUCKET \
  --member="serviceAccount:$SA_EMAIL" --role=roles/storage.legacyBucketReader

# 4. Allow Jenkins to deploy Cloud Run Jobs that run as the runtime account.
#    Terraform already grants this on nba-pipeline-prod and nba-pipeline-dev
#    (jenkins_deployers in infra/envs/*/variables.tf); only needed for another account.
gcloud iam service-accounts add-iam-policy-binding $RUNTIME_SA \
  --project=$PROJECT_ID \
  --member="serviceAccount:$SA_EMAIL" --role=roles/iam.serviceAccountUser

# 5. Create the key file
gcloud iam service-accounts keys create jenkins-ci-key.json \
  --iam-account=$SA_EMAIL --project=$PROJECT_ID
```

Why each role is needed:

| Role | Used by |
|---|---|
| `cloudbuild.builds.editor` | `gcloud builds submit` in `deploy_*.sh` |
| `artifactregistry.writer` | pushing the image to Artifact Registry |
| `run.developer` | creating, updating and executing Cloud Run Jobs |
| `logging.viewer` | `gcloud logging read` in `run_cloud_job_*.sh` |
| `serviceusage.serviceUsageConsumer` | calling GCP APIs on the project |
| `storage.bucketViewer` | `gcloud builds submit` lists the project's buckets to find its default `<project>_cloudbuild` bucket. Without it: *"The user is forbidden from accessing the bucket"* |
| `storage.objectAdmin` + `storage.legacyBucketReader` on the bucket | uploading the source tarball for Cloud Build |
| `iam.serviceAccountUser` on the runtime account | `--service-account` in `create_cloud_run_job_*.sh` |

If a stage fails with `PERMISSION_DENIED`, the error names the missing permission. Add the matching role.

**Handle the key like a password.** `jenkins-ci-key.json` is a long-lived credential. Upload it to Jenkins (step 3), then delete the local copy. Never commit it. You can list or revoke keys later with `gcloud iam service-accounts keys list|delete`.

## 3. Add credentials in Jenkins

**Manage Jenkins -> Credentials -> System -> Global credentials -> Add Credentials.** The IDs must match the Jenkinsfile exactly.

| Kind | ID | Content |
|---|---|---|
| Secret file | `gcp-service-account-key` | `jenkins-ci-key.json` from step 2 |
| Secret file | `gcp-config-sh` | your local `scripts/gcp_config.sh` (gitignored, copy from `gcp_config.sh.example` if needed) |
| Username with password | `github-token` | GitHub username, and as password a fine-grained token for this repository only with **Commit statuses: Read and write** and **Contents: Read-only**. Jenkins scans the repo and posts build statuses with it. When it expires, scans fail and the checks stop |

Re-upload `gcp-config-sh` every time you change `gcp_config.sh` (for example when bumping `SEASON`). Jenkins uses its stored copy, not the file on your disk.

## 4. Create the pipeline job

Use a **Multibranch Pipeline**. A plain Pipeline job also works, but it will not map branches to environments as cleanly.

1. **New Item**, name `NBA-ML-Pipeline`, type **Multibranch Pipeline**, OK.
2. **Branch Sources -> Add source -> GitHub** (from the GitHub Branch Source plugin, part of the suggested plugins). A plain **Git** source also builds, but it cannot post statuses to GitHub.
   - Credentials: `github-token`
   - Repository HTTPS URL: `https://github.com/aurelpow/nba-ml-pipeline.git`
3. **Behaviours:**
   - **Discover branches**, Strategy **All branches**. The default, *Exclude branches that are also filed as PRs*, drops `dev` while it has an open PR, and Jenkins then deletes the `dev` job.
   - Delete **Discover pull requests from origin** and **Discover pull requests from forks**. Branch builds already cover PRs, and a fork PR would run its code on your Jenkins, next to the GCP credentials.
   - Add **Filter by name (with regular expression)** with `(dev|master|feature/.*|hotfix-.*)`. `feature/*` and `hotfix-*` branches deploy to the develop environment.
4. **Build Configuration:** Mode `by Jenkinsfile`, Script Path `Jenkinsfile`.
5. **Scan Multibranch Pipeline Triggers:** tick *Periodically if not otherwise run*, interval 5 minutes. GitHub cannot reach `localhost`, so there is no webhook: a push is built at the next scan.
6. **Save.** Jenkins scans the repository and creates one job per matching branch.

Each build posts a `continuous-integration/jenkins/branch` status on its commit (pending, then success or failure). It shows as a check on GitHub commits and PRs and links to the build at the Jenkins URL (Manage Jenkins -> System), `http://localhost:8080/`, so the link only opens on the machine running Jenkins.

> **Changing the source of an existing job** (for example Git to GitHub) makes Jenkins treat every branch as changed and rebuild it, `master` included, which redeploys production. Before saving, set **Property strategy** to *Named branches get different properties*, with an exception for `master` that adds **Suppress automatic SCM triggering**. Remove it once you want `master` built again: the next scan then builds it.

## 5. Run it

1. Open `NBA-ML-Pipeline -> dev -> Build Now`.
2. Open the build, then **Console Output**, and watch the stages.
3. When `dev` is green, merge to `master`. Jenkins picks it up on the next scan and deploys to production.

After the first successful build, every push to `dev` or `master` is built automatically (within 5 minutes).

## Troubleshooting

| Symptom | Fix |
|---|---|
| `Invalid option type "ansiColor"` | Install the **AnsiColor** plugin (Manage Jenkins -> Plugins) |
| `Could not find credentials entry with ID ...` | A credential ID is misspelled or missing. Compare with step 3 |
| `PERMISSION_DENIED` in a deploy stage | Add the role named in the error to `jenkins-ci` (step 2) |
| `iam.serviceaccounts.actAs` denied | Missing `roles/iam.serviceAccountUser` on the runtime account (step 2, point 4) |
| No Jenkins check on GitHub commits | The branch source must be **GitHub**, not Git (step 4), with the `github-token` credential. A token without *Commit statuses: Read and write* logs `Could not update commit status` in the build |
| Merged to `master` but nothing built | Check the job's **Property strategy** for *Suppress automatic SCM triggering* on `master` (see the note in step 4) |
| Unit Tests fail only in Jenkins | Jenkins runs on a clean checkout. Tests must not depend on local `databases/*.csv` |
| Job deployed but no predictions | Check `SEASON` in `gcp_config.sh` and the deployed job's env vars. A stale season makes the games gate report "no games" |
| Docker permission denied | The Jenkins container needs `/var/run/docker.sock` mounted (already set in [docker-compose.yml](../jenkins/docker-compose.yml)) |

Useful commands:

```bash
docker logs -f jenkins        # Jenkins server log
docker compose -f jenkins/docker-compose.yml restart
docker compose -f jenkins/docker-compose.yml down   # stop, keep data
```
