# Remote control: the relay

The server passes messages between a phone and its computer. Both devices only call the server. The messages are the ones
of [README.md](README.md). The server reads their header, and it cannot read the body of a session message.

Code: `backend/core/remote_control/relay.py` and `backend/core/api/routers/remote_control.py`. A test compares the names
and times in this file with the code.

## Routes

All routes start with `/remote-control`. `{id}` is the computer id.

| Caller | Route | Use |
| --- | --- | --- |
| Computer | `GET computers/{id}/commands` | Stream from the phones |
| Computer | `POST computers/{id}/events` | Batch to one phone, and the sign that the computer runs |
| Computer | `POST computers/{id}/offers` | Open a pairing offer |
| Computer | `DELETE computers/{id}/offers/{offer_id}` | Close it |
| Computer | `POST computers/{id}/signals` | Ask for a push to the paired phones: one for each event id, 30 in an hour and then one summary |
| Phone | `GET computers/{id}/events` | Stream from one computer |
| Phone | `POST computers/{id}/commands` | Batch to the computer |
| Phone | `GET pairing` | Stream of the pairing messages of the account |

**Ids.** `phone_id` is the id that both devices make from the keys of the phone. `pairing_id` (`rp_...`) is the id of the
pairing at the server, for the URLs of the registry. `phone_link_id` is the sign-in of a phone. `offer_id` is a name that
the computer gives to a pairing offer.

## Batches

* Phone: `{"messages": [text, ...]}`, 1 to 100 texts.
* Computer: `{"messages": [text, ...], "phone_id": "..."}` for a session, or `phone_link_id` in place of `phone_id` for a
  pairing. One batch is for one phone. An empty batch, `{"messages": []}`, names no phone.
* The answer is `{"sent": n}`, the number of new messages. A batch goes in completely or not at all.
* **Size.** The server counts the UTF-8 bytes of the texts together: at most 256 KB (262,144 bytes). The JSON around them can
  add 64 KB. So one text of 256 KB is a full batch.
* **Commands.** The server takes only the types of the message list. Its columns `rate` and `consent` say which limit counts
  a command and if it needs the AI consent. The direct route refuses a command that needs it (`server_needed` with the
  reason `consent`, see `README.md`), so this check always happens. A command of a newer app needs a newer server first.
* **Repeats.** After a lost answer, send the same texts again. The server knows a session message by its session and counter,
  and each other message by its text. Another field in the body, such as an id of the batch, does nothing.

## Streams

Server-Sent Events. Each frame with an `id` is a place to continue. After a broken connection, send the last id as
`Last-Event-ID`: nothing is lost and nothing comes twice. Without the header a new session starts, and what waits is
deleted. The newest stream of a device closes the one before it.

| Event | To | Data |
| --- | --- | --- |
| `ready` | all | First frame. `resumed`. Computer: also `removed_phones`. Phone: also `computer_online`. |
| `message` | computer | From a paired phone: `phone_id`, `pairing_id`, `text`. A pairing request: `offer_id`, `phone_link_id`, `text`. |
| `message` | phone | `computer_id`, `text` |
| `phone_connected` | computer | `phone_id`, `pairing_id`. The phone wants a new session: send a hello. |
| `presence` | computer | `phone_id`, `pairing_id`, `connected`. After `ready` for each paired phone, then each change. |
| `removed_phones` | computer | The same list as in `ready`, after each change: `phone_id` and `pairing_id` of each phone to delete. |
| `computer_offline` | phone | `code` (`remote.offline`) |
| `computer_online` | phone | nothing |
| `closed` | all | `code`. The last frame. |

`phone_connected` comes when a phone starts with no `Last-Event-ID`. It also comes for each phone that is connected when the
computer starts with no `Last-Event-ID`, for example after a 410. A phone that continues gives no `phone_connected`: its
session goes on. Then only `presence` tells that it left and came back. If the computer has no session for a phone that comes
back with `connected: true`, for example after a restart of the app, it sends a hello too.

## Times

| Who | Rule |
| --- | --- |
| Server | Sends a comment line (`: ping`) on each stream after 20 seconds with nothing to send. |
| Both devices | No byte for 45 seconds means that the connection is dead: close it and connect again with the last id. This is two heartbeats and a margin. A Mac that changes its Wi-Fi keeps an open connection with no error, so nothing else finds it. In Swift, set `timeoutInterval` of the request, because the event parser drops comments. |
| Computer | Sends a batch each 15 seconds, also an empty one. |
| Server | 45 seconds after the last batch the computer is offline, also when its stream is open. Its stream then closes. |
| Server | A phone is not connected when its stream closed. If a server process died, this takes up to 15 seconds. |
| Server | Looks for a change of the other side each 3 seconds. |
| Server | Messages wait at most 10 minutes for a phone that is away. Commands never wait for a computer that is offline. |

## Pairing

1. The computer shows a code and opens its offer: `{"offer_id", "offer"}`. The offer is open for 5 minutes, or until the
   computer closes it or opens another one. While the code is on the screen, the computer opens the same offer again after
   each `ready` with `resumed: false`, because the server can have lost it. This gives no new tries.
2. The phone opens `GET pairing`. It gets the open offer of each computer of its account, now and later. With a QR code it
   takes the offer with that computer id. With a typed code it takes the one with a correct MAC.
   A phone that continues also gets what was opened while it was away. An older offer can come after a newer one, so check
   the MAC of each offer and do not keep only the last one. An offer that ended can still arrive. Its request then gets
   `remote.not_pairing`.
3. The phone sends `pair.request` to `POST computers/{id}/commands`, with the `computer_id` of that frame.
4. The computer gets it with `offer_id` and `phone_link_id`. It sends `pair.reveal` and `pair.result` with `phone_link_id`,
   and gives the same `phone_link_id` to the registry. It adds the phone there before it sends `pair.result`.

## Codes

Each failed step has its own code. 429 has `retry_after` in seconds and the header `Retry-After`.

| Step | Status and code | What the device does |
| --- | --- | --- |
| Sign-in of this device | 401 `desktop.link_revoked` | Sign in again |
| Computer | 403 `desktop.scope_missing` | A person removed this computer: ask for a new approval in the browser |
| Caller | 403 `auth.phone_session_required` | Only a phone can call this route |
| Relay | 503 `remote.unavailable` | Try again with growing waits, with the last id. Also while a server process stops. |
| Computer | 404 `remote.computer_not_found` | Computer: prove the key again. This fails after a removal by a person. Phone: read the list again. |
| Push signal | 400 `remote.invalid_signature` | Computer: drop the signal. The key or the sign-in is not the one that the server has. |
| Computer | 409 `remote.phone_control_off` | Tell the person to turn it on. Also after a person removed the computer. |
| Computer | 409 `remote.computer_signed_out` | Tell the person to sign in on the computer and allow phone control |
| Computer | 409 `remote.offline` | The computer is not connected. Nothing waits. |
| Pairing | 403 `remote.not_paired` | The pairing ended: end the session |
| Pairing | 409 `remote.not_pairing` | The computer shows no code now |
| Phone | 409 `remote.phone_offline` | The phone is away for more than 10 minutes: end its session |
| Stream | 410 `remote.cursor_expired` | Connect again with no id, and start a new session |
| Consent | 403 `ai_consent.required` | Ask the person. The whole batch was refused. |
| Message | 400 `remote.invalid_message`, `remote.unknown_command`, `remote.wrong_device` | Do not send it again |
| Size | 413 `remote.batch_too_large` with `limit` and `unit` | Split the batch |
| Limit | 429 `remote.command_rate`, `remote.part_rate`, `remote.pairing_tries`, `remote.stream_rate`, `remote.offer_rate` | Wait |
| Limit | 429 `remote.queue_full` | The other side reads too slowly. Wait. |

Codes only in `closed`. After each of them connect again, with the last id if nothing else is said:

| Code | Meaning |
| --- | --- |
| `remote.stream_reset` | The server lost the place, or the computer was silent for 45 seconds. The last id then gives 410. |
| `remote.stream_replaced` | A newer stream of the same device is open. Connect again only if this device did not open it. |
| `remote.server_restart` | The server process stops |

`closed` can also have a code of the first table, for example when the person removed the phone.
