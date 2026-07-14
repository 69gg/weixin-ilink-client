# Protocol compatibility

The current compatibility target is `@tencent-weixin/openclaw-weixin` 2.4.6.
Wire constants are centralized in `weixin_ilink_client.constants`; package
version and protocol compatibility version are intentionally separate.

Implemented endpoints:

- `ilink/bot/get_bot_qrcode`
- `ilink/bot/get_qrcode_status`
- `ilink/bot/getupdates`
- `ilink/bot/sendmessage`
- `ilink/bot/getuploadurl`
- `ilink/bot/getconfig`
- `ilink/bot/sendtyping`
- `ilink/bot/msg/notifystart`
- `ilink/bot/msg/notifystop`

`getupdates` is exposed as an uncommitted `UpdateBatch`. The high-level `run`
loop saves context tokens before dispatch, records a message as handled only
after the handler succeeds, and commits the cursor after the complete batch.
This gives at-least-once processing with bounded durable deduplication.

Outbound media is encrypted with AES-128-ECB and PKCS7 padding. The library
supports both base64(raw key) and base64(ASCII hexadecimal key) forms observed
on inbound messages. It emits the latter form used by the compatibility target.

Quoted replies and outbound voice do not have a compatible 2.4.6 wire behavior
and therefore raise `UnsupportedCapabilityError` instead of silently degrading.
