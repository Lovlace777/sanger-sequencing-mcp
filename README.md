# Sanger Sequencing MCP (`sanger-sequencing-mcp`)

<p>
  <a href="https://github.com/Lovlace777/sanger-sequencing-mcp/actions/workflows/ci.yml"><img src="https://github.com/Lovlace777/sanger-sequencing-mcp/actions/workflows/ci.yml/badge.svg" alt="CI" /></a>
  <img src="https://img.shields.io/badge/Python-%E2%89%A53.11-3776AB?logo=python&logoColor=white" alt="Python >= 3.11" />
  <img src="https://img.shields.io/badge/Protocol-MCP%20stdio-111827" alt="MCP stdio" />
  <img src="https://img.shields.io/badge/AB1%20Parser-Zero%20Native%20Deps-0F766E" alt="AB1 Parser" />
  <a href="./LICENSE"><img src="https://img.shields.io/badge/License-MIT-64748B" alt="MIT License" /></a>
</p>

A read/export-only **Model Context Protocol (MCP) server & CLI** for querying, syncing, verifying, and parsing Sanger sequencing orders, reaction metadata, and raw `.ab1` / `.seq` / `.fasta` trace files from **BGI Genomics (华大基因)** and **Tsingke Biotechnology (擎科生物)** — designed for AI coding & scientific agents in molecular cloning and enzyme engineering workflows.

---

## Why This Exists

Wet-lab protein & enzyme engineering workflows produce dozens of Sanger sequencing orders and hundreds of trace files across vendor portals every week. Instead of manually paging through portal UIs, checking fuzzy order matches, downloading nested ZIPs, and guessing failed vs. pending reactions, `sanger-sequencing-mcp` exposes **7 structured, safety-bounded MCP tools** (plus a mirror CLI) directly to AI agents.

---

## Security & Reliability Guarantees

- **Strict Read-Only Vendor Scope**: Only queries and downloads results. Never places orders, cancels orders, requests re-sequencing, modifies payments, or edits experiments.
- **Encrypted Windows Session Vault (`seqmcp/vault.py`)**: Cookies/tokens are never stored in plaintext inside the repo. Uses an ephemeral RSA-OAEP-2048 + AES-256-GCM ingest envelope sealed under Windows DPAPI (`CryptProtectData` / `CryptUnprotectData`) in `%LOCALAPPDATA%\SequencingMCP`.
- **Anti-Prefix-Collision Order Filtering (`seqmcp/client.py`)**: Vendor endpoints treat order lookups as substring matches (e.g., searching `H123` returns supplemental orders like `H123-1`). All pagination is fetched completely and filtered strictly by exact `order_number`.
- **Zip Slip & Archive Integrity Protection**: Validates every downloaded ZIP before touching disk (`PurePosixPath` traversal rejection, compression-ratio bomb checks, size limits, full CRC32 verification, and SHA256-deduplicated `manifest.json` per order).
- **Zero-Dependency ABIF (`.ab1`) Parser (`seqmcp/abi.py`)**: Pure-Python `struct` parser extracting `PBAS` base calls and `PCON` Phred quality arrays directly from `.ab1` entries inside ZIP archives to compute sequence length, `N` count, `Q20`, and `Q30` base statistics.

---

## MCP Tools (7 Tools via `stdio`)

| Tool | Annotation | Description |
|---|---|---|
| `sequencing_status` | Read-only | Verify local encrypted session and return order counts + latest order |
| `sequencing_list_orders` | Read-only | Paginated order listing with date range and exact order-number filtering |
| `sequencing_list_samples` | Read-only | Inspect sample/reaction IDs, primers, QC flags, reaction status, and assembly status |
| `sequencing_download_order` | Idempotent | Download `results`, `assembly`, or `combined` ZIP with CRC/SHA256 verification |
| `sequencing_sync` | Idempotent | Sync a date window (default 30 days), tracking per-order `downloaded`/`unchanged`/`pending`/`error` |
| `sequencing_local_files` | Local-only | List locally archived manifests, ZIPs, SHA256 digests, and timestamps without network access |
| `sequencing_read_result` | Local-only | Safely inspect `.ab1` (sequence + Q20/Q30 metrics) or `.seq`/`.fasta`/`.txt` inside `data/` |

---

## Quick Start (Windows)

```powershell
# 1. Install dependencies
python -m pip install -r requirements.txt

# 2. Initialize local DPAPI-protected RSA ingest keypair
python cli.py init-auth

# 3. Import an encrypted browser session envelope (*.envelope.json -> stored in %LOCALAPPDATA%\SequencingMCP)
python cli.py import-session path\to\session.envelope.json

# 4. Run CLI queries or start the MCP stdio server
python cli.py status --provider bgi
python cli.py sync --provider tsingke --since 2026-10-01
python -u server.py
```

Or register directly as an MCP server in your agent runtime:

```powershell
.\install.ps1
```

---

## Running Tests

Unit tests use `httpx.MockTransport` and synthetic binary ABIF fixtures — no live vendor credentials or network access needed:

```powershell
$env:PYTEST_DISABLE_PLUGIN_AUTOLOAD="1"
pytest -q tests/test_client.py tests/test_abi.py
```

## License

[MIT](./LICENSE) © 2026 Jiang Xing (`Lovlace777`)
