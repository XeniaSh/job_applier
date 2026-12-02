# Deployment files

Generic, versioned copies of the production deployment. Documentation and
procedures: [docs/vps-deployment.md](../docs/vps-deployment.md); rules:
[docs/agent-workflow.md](../docs/agent-workflow.md).

| File | Runs on | Purpose |
|---|---|---|
| `systemd/job-applier.service` | server | Job Applier under `jobapplier`, resource limits, graceful SIGINT stop |
| `systemd/job-applier-backup.service` | server | One-shot consistent state backup |
| `systemd/job-applier-backup.timer` | server | Daily 04:00 (server local time) backup trigger |
| `bin/backup-state.sh` | server | SQLite online backup + `integrity_check`, JSON state and prepared files, 14-day retention |
| `bin/deploy.sh` | server (root, piped over SSH) | Deploy or roll back an approved `origin/main` commit |
| `bin/pull-backups.sh` | Mac | Download and verify backup archives into the ignored `data/vps-backups/` |

Parameters are environment variables with production defaults
(`JOB_APPLIER_BASE=/opt/job-applier`, `JOB_APPLIER_USER=jobapplier`, ...).
No server address, key path, credential or production data belongs in this
directory. Installed copies are changed only with explicit approval;
`deploy.sh` never installs these files.
