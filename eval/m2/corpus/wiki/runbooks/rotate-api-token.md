# Rotate the registry API token

The package registry token expires after 90 days. Rotate it before the expiry date;
an expired token makes every sync fail with HTTP 401.

## Rotate

1. Create a new token in the registry console with the `read:packages` scope.
2. Run `orbit auth rotate --provider registry` and paste the new token when prompted.
3. Run `orbit sync --dry-run` and confirm the registry reports the new token.
4. Revoke the old token after 24 hours, once every worker has picked up the new one.

## Verify

`orbit auth status` prints the token fingerprint and its expiry date. It never
prints the token itself. If the fingerprint still matches the old token, restart
the sync workers; they read the credential file at startup.
