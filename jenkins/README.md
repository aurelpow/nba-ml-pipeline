# Jenkins

Local Jenkins in Docker ([Jenkins.Dockerfile](Jenkins.Dockerfile), [docker-compose.yml](docker-compose.yml)) that runs the root [Jenkinsfile](../Jenkinsfile): tests, then deploy and run the Cloud Run job of the branch's environment.

```bash
cd jenkins
docker compose up -d --build   # http://localhost:8080
```

Setup, credentials, service account and troubleshooting: [docs/JENKINS_SETUP.md](../docs/JENKINS_SETUP.md).

Jenkins only runs while this machine is on, and GitHub cannot reach `localhost`, so branches are scanned every 5 minutes instead of using a webhook.
