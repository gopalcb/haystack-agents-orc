Archive completed run logs from `storage-and-analytics/logs/` to `local-agents-bucket/run-logs/`.

Use `run_cli` with the Local Agents repository as the working directory to run:

```sh
.venv/bin/python -c 'from services.silo_storage import save_logs; save_logs()'
```

The archive function skips active logs, keeps the newest completed log, and removes each older log after uploading it. Report whether the command succeeded and surface any upload error.
