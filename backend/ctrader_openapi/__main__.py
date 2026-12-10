"""Owner setup for the read-only cTrader Open API link. Run from the backend folder:

    python -m ctrader_openapi setup     # store the Open API client ID + secret (encrypted, DPAPI)
    python -m ctrader_openapi status    # non-secret status: what is configured
    python -m ctrader_openapi forget    # delete everything stored for cTrader (app credentials and tokens)

Secrets are typed at a hidden prompt and written only to the encrypted vault; they are never
printed, logged or saved in the repository.
"""
from __future__ import annotations

import getpass
import json
import sys

import credential_vault
from . import oauth


def main(argv: list[str]) -> int:
    cmd = argv[0] if argv else "status"
    if cmd == "setup":
        if not credential_vault.available():
            print("Encrypted storage (Windows DPAPI) is unavailable on this platform; nothing stored.")
            return 2
        print("Create an application at https://openapi.ctrader.com/apps and add this redirect URI:")
        print("   ", oauth.redirect_uri())
        cid = input("Client ID: ").strip()
        secret = getpass.getpass("Client secret (hidden): ").strip()
        if not cid or not secret:
            print("Both values are required; nothing stored.")
            return 1
        credential_vault.update(oauth.VAULT_ENTRY, client_id=cid, client_secret=secret)
        print("Stored (encrypted for this Windows user). Restart the engine, then use Settings > Connect cTrader.")
        return 0
    if cmd == "status":
        print(json.dumps({**oauth.token_summary(), "vault_keys": credential_vault.describe(oauth.VAULT_ENTRY)["keys"]},
                         indent=2))
        return 0
    if cmd == "forget":
        print("Deleted." if credential_vault.delete(oauth.VAULT_ENTRY) else "Nothing stored.")
        return 0
    print(__doc__)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
