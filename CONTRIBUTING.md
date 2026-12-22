# Contributing to BrowserPilot

Thank you for your interest in improving **BrowserPilot**!

## Development Setup

1. Clone this repository.
2. Start the zero-dependency standalone backend:
   ```bash
   python server/standalone.py --ai-url http://127.0.0.1:11434 --protocol ollama --model qwen2.5:14b
   ```
3. Load `extension/` unpacked via `chrome://extensions` (Developer mode).
4. Run the verification suite before opening a PR:
   ```bash
   python tests/test_suite.py
   python build.py
   ```

## Guidelines

- Keep `server/standalone.py` and `server/ext_api.py` free of mandatory third-party dependencies.
- Never log, persist, or send plaintext passwords/tokens from `api_sense.js`, Record Mode, or the Account Vault.
- Preserve both **Claude Warm Editorial** and **Apple Crisp** themes across light and dark modes.
- Keep `node --check` passing on all `extension/*.js` files.
