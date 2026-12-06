# ASUS model runner plan

1. List the ASUS machine's installed GGUF models in `~/models` over SSH. Show them in the existing model picker before starting inference. Keep the Mac's local MLX discovery in the same picker.
2. On ASUS model confirmation, reuse or start llama.cpp on port 6669 over SSH. Open an SSH forward on Mac loopback port 16669, resolve the selected GGUF against the server catalog, and make a short completion with that model.
3. Save the remote address, verified model ID, and forwarded API URL in the existing SQLite and JSON settings. Reopen the forward before chat requests as needed and preserve the previous selection if verification fails.
4. Test SSH inventory, router and tunnel startup, model selection, persistence, error reporting, and the existing Mac picker. Verify the actual ASUS flow if the workspace can reach SSH.
