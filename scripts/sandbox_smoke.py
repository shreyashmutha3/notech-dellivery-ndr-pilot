"""Opt-in live TMS sandbox smoke & contract runner (NEVER run automatically by pytest).

Features:
- Reads TMS_BASE_URL, TMS_API_KEY, and TMS_PATH_* strictly from environment variables.
- Optionally provisions a sandbox tenant via POST /v1/sandbox/tenants when --provision-tenant
  is explicitly passed and TMS_API_KEY is unset.
- Validates OpenAPI / docs reachability at TMS_BASE_URL (default: https://d2fx6o52qv8n2b.cloudfront.net/).
- Checks every TMS_PATH_* contract loudly (PASS / FAIL / SKIPPED) so unconfirmed live paths
  never silently write to TMS.
- Runs ONE idempotent read check (GET ndr_feed page=1, page_size=1) only when both
  TMS_API_KEY and TMS_PATH_NDR_FEED are configured.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import dataclass, field
from typing import Any

import httpx

DEFAULT_SANDBOX_BASE_URL = "https://d2fx6o52qv8n2b.cloudfront.net"
PATH_ENV_VARS = [
    "TMS_PATH_NDR_FEED",
    "TMS_PATH_PINCODE",
    "TMS_PATH_REATTEMPT",
    "TMS_PATH_ADDRESS_UPDATE",
    "TMS_PATH_PREPAID",
    "TMS_PATH_RTO",
    "TMS_PATH_OPT_OUT",
]


@dataclass
class CheckResult:
    name: str
    status: str  # PASS | FAIL | SKIPPED
    detail: str


@dataclass
class SmokeReport:
    base_url: str
    results: list[CheckResult] = field(default_factory=list)

    def add(self, name: str, status: str, detail: str) -> None:
        self.results.append(CheckResult(name=name, status=status, detail=detail))

    def counts(self) -> dict[str, int]:
        return {
            "PASS": sum(1 for r in self.results if r.status == "PASS"),
            "FAIL": sum(1 for r in self.results if r.status == "FAIL"),
            "SKIPPED": sum(1 for r in self.results if r.status == "SKIPPED"),
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "base_url": self.base_url,
            "counts": self.counts(),
            "checks": [r.__dict__ for r in self.results],
        }


def run_smoke_checks(
    *,
    base_url: str,
    api_key: str,
    provision_tenant: bool = False,
    strict_paths: bool = False,
    timeout: float = 10.0,
) -> SmokeReport:
    base = base_url.rstrip("/")
    report = SmokeReport(base_url=base)

    # 1. Check OpenAPI / docs reachability at root
    try:
        with httpx.Client(timeout=timeout, follow_redirects=True) as client:
            resp = client.get(f"{base}/")
            if resp.status_code < 400:
                snippet = resp.text[:120].replace("\n", " ").strip()
                report.add("openapi_docs_reachable", "PASS", f"HTTP {resp.status_code} ({snippet!r})")
            else:
                report.add("openapi_docs_reachable", "FAIL", f"HTTP {resp.status_code} from {base}/")
    except Exception as exc:
        report.add("openapi_docs_reachable", "FAIL", f"Unreachable: {exc}")

    # 2. Optional sandbox tenant provisioning (documented in README.md)
    effective_key = api_key.strip()
    if not effective_key and provision_tenant:
        try:
            with httpx.Client(timeout=timeout) as client:
                resp = client.post(
                    f"{base}/v1/sandbox/tenants",
                    json={"name": os.getenv("SANDBOX_TENANT_NAME", "notech-dellivery-smoke")},
                )
                if 200 <= resp.status_code < 300:
                    body = resp.json()
                    cand = body.get("api_key") or body.get("key") or body.get("token") or ""
                    if cand:
                        effective_key = str(cand)
                        report.add(
                            "sandbox_tenant_provision",
                            "PASS",
                            f"Provisioned tenant key (masked: ****{effective_key[-4:]})",
                        )
                    else:
                        report.add(
                            "sandbox_tenant_provision",
                            "FAIL",
                            f"HTTP {resp.status_code} but no api_key field in response keys={list(body.keys())}",
                        )
                else:
                    report.add("sandbox_tenant_provision", "FAIL", f"HTTP {resp.status_code}: {resp.text[:160]}")
        except Exception as exc:
            report.add("sandbox_tenant_provision", "FAIL", f"Request failed: {exc}")
    elif not effective_key:
        report.add(
            "sandbox_tenant_provision",
            "SKIPPED",
            "TMS_API_KEY not set (pass --provision-tenant to call POST /v1/sandbox/tenants)",
        )
    else:
        report.add(
            "sandbox_tenant_provision",
            "PASS",
            f"Using TMS_API_KEY from env (masked: ****{effective_key[-4:]})",
        )

    # 3. Validate TMS_PATH_* contract configuration loudly
    configured_paths: dict[str, str] = {}
    for var in PATH_ENV_VARS:
        val = os.getenv(var, "").strip()
        if val:
            configured_paths[var] = val
            report.add(f"contract:{var}", "PASS", f"Configured -> {val}")
        else:
            status = "FAIL" if strict_paths else "SKIPPED"
            report.add(
                f"contract:{var}",
                status,
                "UNCONFIGURED — verify exact path from OpenAPI docs before enabling live writes",
            )

    # 4. Run ONE idempotent read check (never mutates TMS)
    feed_path = configured_paths.get("TMS_PATH_NDR_FEED")
    if effective_key and feed_path:
        try:
            with httpx.Client(timeout=timeout) as client:
                resp = client.get(
                    f"{base}{feed_path}",
                    params={"page": 1, "page_size": 1},
                    headers={"Authorization": f"Bearer {effective_key}"},
                )
                if 200 <= resp.status_code < 300:
                    report.add(
                        "read_ndr_feed_smoke",
                        "PASS",
                        f"HTTP {resp.status_code} (idempotent GET page=1&page_size=1 succeeded)",
                    )
                else:
                    report.add("read_ndr_feed_smoke", "FAIL", f"HTTP {resp.status_code}: {resp.text[:160]}")
        except Exception as exc:
            report.add("read_ndr_feed_smoke", "FAIL", f"GET failed: {exc}")
    else:
        report.add(
            "read_ndr_feed_smoke",
            "SKIPPED",
            "Requires both TMS_API_KEY and TMS_PATH_NDR_FEED (dry-run only; zero live writes performed)",
        )

    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="Opt-in Dellivery TMS sandbox smoke & contract runner")
    parser.add_argument(
        "--provision",
        "--provision-tenant",
        dest="provision_tenant",
        action="store_true",
        help="Call POST /v1/sandbox/tenants if TMS_API_KEY is unset.",
    )
    parser.add_argument(
        "--strict-paths",
        action="store_true",
        help="Treat unconfigured TMS_PATH_* env vars as FAIL instead of SKIPPED.",
    )
    parser.add_argument("--timeout", type=float, default=10.0)
    parser.add_argument("--json", action="store_true", help="Emit JSON report.")
    args = parser.parse_args()

    base_url = os.getenv("TMS_BASE_URL", DEFAULT_SANDBOX_BASE_URL)
    api_key = os.getenv("TMS_API_KEY", "")

    report = run_smoke_checks(
        base_url=base_url,
        api_key=api_key,
        provision_tenant=args.provision_tenant,
        strict_paths=args.strict_paths,
        timeout=args.timeout,
    )

    if args.json:
        print(json.dumps(report.to_dict(), indent=2))
    else:
        print(f"Dellivery TMS Sandbox Smoke Report — {report.base_url}")
        print("-" * 72)
        for r in report.results:
            print(f"[{r.status:7s}] {r.name}: {r.detail}")
        c = report.counts()
        print("-" * 72)
        print(f"Summary: PASS={c['PASS']} FAIL={c['FAIL']} SKIPPED={c['SKIPPED']}")

    return 1 if report.counts()["FAIL"] > 0 else 0


if __name__ == "__main__":
    sys.exit(main())
