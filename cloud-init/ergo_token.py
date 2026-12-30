"""Create a short-lived Bedrock-only bearer token, without exposing IMDS to dev.

Run only as a root-owned systemd one-shot. No model invocation or network search
occurs here. The file lives in /run (not EBS), is read by PID1 for OpenCode, and
is replaced every time the token service starts. Never print the bearer token.
"""
import os
import re
import sys
import tempfile
from datetime import timedelta
from pathlib import Path


def write_token(region, destination, provider=None, token_factory=None):
    if not re.fullmatch(r"[a-z]{2}(?:-[a-z]+)+-[0-9]+", region):
        raise ValueError("Invalid Bedrock region")
    destination = Path(destination)
    destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Fail closed: never leave a stale token after an unsuccessful refresh.
    destination.unlink(missing_ok=True)
    if provider is None:
        from botocore.credentials import InstanceMetadataProvider
        from botocore.utils import InstanceMetadataFetcher
        # Ignore env/shared credential files; never sign using an admin profile.
        provider = InstanceMetadataProvider(iam_role_fetcher=InstanceMetadataFetcher(timeout=3, num_attempts=3))
    if token_factory is None:
        from aws_bedrock_token_generator import provide_token
        token_factory = provide_token
    token = token_factory(region=region, aws_credentials_provider=provider, expiry=timedelta(hours=2))
    if not isinstance(token, str) or not token.startswith("bedrock-api-key-") or not re.fullmatch(r"[A-Za-z0-9+/=_&.%-]+", token):
        raise RuntimeError("Unexpected Bedrock bearer token format")
    with tempfile.NamedTemporaryFile(mode="w", prefix=".token-", dir=destination.parent, delete=False) as f:
        temp = Path(f.name)
        try:
            os.fchmod(f.fileno(), 0o600)
            f.write("AWS_BEARER_TOKEN_BEDROCK=" + token + "\n")
            f.flush()
            os.fsync(f.fileno())
            os.replace(temp, destination)
        finally:
            temp.unlink(missing_ok=True)


if __name__ == "__main__":
    try:
        os.umask(0o077)
        if os.geteuid() != 0:
            raise PermissionError("Token service requires root")
        write_token(sys.argv[1], "/run/dev-ergo/token.env")
    except Exception:
        # Exception details can include credential material. Keep logs generic.
        print("Ergo token generation failed; check instance role and SDK installation.", file=sys.stderr)
        sys.exit(1)
