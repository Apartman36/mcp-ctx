# Security Policy

## Supported Versions

Only the latest release on `main` receives security fixes and updates:

| Version | Supported |
| ------- | --------- |
| `0.1.x` | Yes |

## Security Boundaries & Protections

- **Zero runtime dependencies:** `mcp-ctx` uses only the Python 3.11+ standard library, keeping the supply chain minimal.
- **No shell execution:** Subprocesses are spawned strictly with `subprocess.Popen(..., shell=False)`.
- **Bounded protocol parsing:** JSON-RPC stdio lines and cumulative `tools/list` responses enforce strict byte caps (`16 MiB` default), timeouts (`15s` default), pagination caps, and recursion depth caps (`64` levels) to prevent OOM or stack exhaustion on untrusted schemas.
- **Continuous fuzzing & static analysis:** Every change runs CodeQL (Python), ClusterFuzzLite (Atheris), and OpenSSF Scorecard.

## Reporting a Vulnerability

Please report suspected security vulnerabilities privately via GitHub Private Vulnerability Reporting rather than opening a public issue:

- **Private Advisory Form:** https://github.com/Apartman36/mcp-ctx/security/advisories/new
- **Published Advisories:** https://github.com/Apartman36/mcp-ctx/security/advisories

When reporting, include reproduction steps, affected command or function, and Python/OS versions.

## Response Timeline

- **Initial acknowledgement:** within 48 hours
- **Triage & severity assessment:** within 5 business days
- **Coordinated disclosure window:** 90 days from initial report
