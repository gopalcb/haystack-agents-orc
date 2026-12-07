Archive a specified completed standalone log from `.runtime/logs/` to the log prefix in root `silo.json`.

Use `run_cli` with the Local Agents repository as the working directory to run:

```sh
.venv/bin/python -c 'import sys; from services.silo_storage import upload_log_file_silo_bucket; upload_log_file_silo_bucket(sys.argv[1])' .runtime/logs/COMPLETED.log
```

Confirm that the log is closed before uploading. The local file stays in place. Report whether the command succeeded and surface any upload error.
