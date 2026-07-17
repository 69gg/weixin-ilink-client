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

Each inbound `MessageItem` may carry `ref_msg` with a summary `title` and one
nested `message_item`. The client parses that structure as `RefMessage` and can
attach a caller-provided text preview to outbound text or media items. The wire
shape is:

```json
{
  "type": 1,
  "text_item": {"text": "reply"},
  "ref_msg": {
    "title": "quoted message",
    "message_item": {"type": 1, "text_item": {"text": "original"}}
  }
}
```

The protocol embeds quoted content rather than resolving a message ID. The
legacy `reply_to=<id>` argument therefore remains unsupported; integrations
must resolve the ID in their own scoped history and pass a `RefMessage`.

Outbound voice accepts Tencent SILK (`\x02#!SILK_V3`) and uses upload media
type `4`. The resulting item has type `3` and a `voice_item` containing the
encrypted media reference, SILK encoding type `6`, sample metadata, and an
accurate `playtime` in milliseconds. Encoding source audio to Tencent SILK is
intentionally left to the integrating application. This outbound shape is an
observed iLink extension beyond the 2.4.6 compatibility target's send helpers.
