# ASUS model runner plan

1. List the ASUS GGUF model IDs in the static model catalog alongside the local MLX models.
2. Connect directly to `http://192.168.68.50:6669/v1` and start llama.cpp over SSH if the API is unavailable. Verify a selection with a short completion using its served model ID.
3. Save the verified selection as JSON and resolve the runner's current address from the catalog when loading it. Preserve the previous selection if verification fails.
4. Test direct API selection, persistence, error reporting, and the local MLX picker.
