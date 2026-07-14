# Security

Report security issues privately to `pylindex@qq.com` rather than opening a
public issue with credentials or message data.

Bot tokens, context tokens, QR payloads, raw iLink user IDs, and CDN parameters
must be treated as secrets. The bundled CLI stores local credentials in files
with mode `0600`; framework integrations should use their own secret store.

The client accepts only absolute HTTPS service and CDN URLs. HTTP redirects are
not followed automatically, and QR endpoint changes are handled only through
the explicit iLink redirect status.
