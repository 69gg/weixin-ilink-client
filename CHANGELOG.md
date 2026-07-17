# Changelog

## 0.1.3

- Add typed ordered multi-item bot messages with bounded concurrent uploads.
- Retry transient `getuploadurl` and CDN upload failures with bounded backoff.
- Preserve all existing single-item text, media, voice, and reference APIs.

## 0.1.2

- Add typed outbound Tencent SILK voice upload and delivery.
- Preserve content-based quoted references on outbound voice items.
- Validate voice payload headers, duration, sample metadata, and media limits.

## 0.1.1

- Parse typed inbound `ref_msg` quoted-message metadata, including nested media.
- Add content-based quoted references to outbound text and media sends.
- Centralize package-version bot-agent strings.

## 0.1.0

- Add typed asynchronous QR login and iLink protocol transport.
- Add durable long polling, context-token storage, and deduplication.
- Add encrypted image, video, file, and inbound voice media handling.
- Add diagnostic CLI and Trusted Publishing workflow.
