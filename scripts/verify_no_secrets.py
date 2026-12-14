from __future__ import annotations

import re
import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN_PATH_SUFFIXES = (
    ".secrets.json",
    ".model_config.json",
    ".key",
    ".pem",
)
SECRET_PATTERNS = {
    "provider API key": re.compile(rb"\bsk-[A-Za-z0-9_-]{16,}"),
    "private key": re.compile(rb"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    "private dashboard route": re.compile(rb"/" rb"ops(?:\b|[-/])"),
}


def tracked_paths() -> list[Path]:
    output = subprocess.check_output(
        ["git", "ls-files", "-z"], cwd=ROOT
    )
    return [ROOT / item.decode("utf-8") for item in output.split(b"\0") if item]


def main() -> None:
    findings: list[str] = []
    for path in tracked_paths():
        relative = path.relative_to(ROOT).as_posix()
        lower = relative.lower()
        if lower == ".env" or lower.endswith(FORBIDDEN_PATH_SUFFIXES):
            findings.append(f"forbidden path: {relative}")
            continue
        if lower.startswith("backups/") and not lower.endswith((".cms", ".sha256", ".md")):
            findings.append(f"unencrypted backup path: {relative}")
            continue
        data = path.read_bytes()
        for label, pattern in SECRET_PATTERNS.items():
            if pattern.search(data):
                findings.append(f"{label}: {relative}")
        for candidate in re.findall(rb"(?<!\d)(?:\d{1,3}\.){3}\d{1,3}(?!\d)", data):
            value = candidate.decode("ascii")
            if not value.startswith("127.") and value != "0.0.0.0":
                findings.append(f"non-loopback IPv4 address: {relative}")
                break
    if findings:
        raise SystemExit("Secret scan failed:\n" + "\n".join(findings))
    print("Secret scan passed")


if __name__ == "__main__":
    main()
