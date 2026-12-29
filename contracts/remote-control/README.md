# Remote control: pairing, encrypted sessions and the message list

A phone can steer chats that run commands on a person's computer. This contract lets the two devices trust each
other's keys and encrypt between them. The server between them is not trusted. The module has no network, storage or
screen code, and it does not know which route carries a message.

| Side | Code |
| --- | --- |
| Computer | `backend/core/remote_control/pairing.py`, `session.py`, `protocol.py` |
| Phone | `ios/Packages/SkynetCore/Sources/SkynetCore/RemoteControl/`, keys in `ios/App/RemoteKey/` |
| Shapes | `pairing.schema.json`, `protocol.schema.json` (made from the table in `protocol.py`) |
| Test vectors | `vectors/pairing.json`, `vectors/protocol.json` (made by Python), `vectors/pairing-swift.json`, `vectors/protocol-swift.json` (made by Swift) |
| Direct connection | `backend/core/local/remote/local_listener.py`, `network_addresses.py`, `vectors/direct.json` |

## Threats and controls

Python tests are in `backend/core/remote_control/tests/`. Swift tests are in
`ios/Packages/SkynetCore/Tests/SkynetCoreTests/RemoteControl/`.

| Threat | Control | Test |
| --- | --- | --- |
| Someone takes the account | A sign-in alone gives no control. A phone must pair, and a person at the computer confirms it. | `test_no_allow_stores_nothing`, `test_sixth_try_is_refused`, `test_late_secret_is_refused` |
| Someone takes the phone session token | Each session and each command needs a signature from a P-256 key in the Secure Enclave. The keys cannot leave the phone. | `test_computer_refuses_a_bad_answer` (wrong phone), `test_command_vectors` and `test_invalid_commands` (wrong key and signature). The Secure Enclave needs the check on an iPhone below. |
| Someone takes the open phone | The command key asks for Face ID or the passcode when a computer is opened. This is valid for at most 5 minutes, also while the app stays open, and ends when the phone locks. Each approve asks again. So does each text in a chat that acts with no question. The computer or web can remove the phone at once. | `test_removed_phone_is_refused`, `eachCommandUsesItsKey`. The Face ID part needs the check on an iPhone below. |
| Our server reads content | The body of each message is encrypted between phone and computer. | `test_messages_go_both_ways`, `test_changed_message_is_refused_and_changes_nothing`, `refusesAChangedMessage` |
| Our server swaps a key | Both keys have a MAC from a secret that never goes to the server. | `test_computer_refuses_a_bad_request`, `test_offer_shows_no_secret`, `refusesABadMessage` |
| Someone sees the pairing code and uses it first | The phone and the computer show the same 6 digits. The person compares them before "Allow". | `test_changed_keys_or_name_change_the_digits`, `test_phone_needs_the_person_for_a_typed_code`, `test_used_secret_is_refused`, `changedNameOrKeysChangeTheDigits` |
| Someone gets a key later and has old encrypted messages | Session keys come from one-time keys. Both sides delete them when the session ends. | `test_message_of_another_session_is_refused`, `test_each_session_has_new_keys`, `test_session_ends_after_24_hours`, `test_idle_session_drops_its_keys`, `sessionEndsAfter24Hours` |

## Standard parts

| Part | Use |
| --- | --- |
| P-256, X9.63 uncompressed, 65 bytes | All public keys. Another form, or a point that is not on the curve, is `bad_key` or `malformed`. |
| ECDSA P-256 with SHA-256, raw `r` and `s`, 64 bytes | Session signatures. ECDSA accepts two forms of one signature, so never use a signature as an id. |
| ECDH P-256 | One-time keys of a session |
| HKDF-SHA256 | MAC keys, digits, traffic keys |
| HMAC-SHA256, 32 bytes, compared in constant time | Pairing messages |
| ChaCha20-Poly1305, 32-byte key, 16-byte tag | Session messages |

Python uses `cryptography`. Swift uses CryptoKit, and `swift-crypto` on Linux.

**Nonce.** 4 zero bytes, then the message counter as 8 bytes, big-endian. The counter starts at 1 and goes up by 1.
Each key encrypts in one direction of one session only, so a nonce never repeats with one key. The counter goes up
before the encryption. A session at the last counter (2^53 - 1) refuses to send.

## Canonical bytes

JSON is only the way to carry values. Nobody signs or MACs JSON. Each byte string that is signed, MACed, hashed or
authenticated has this form: an ASCII label, then the fields in a fixed order.

* Bytes or UTF-8 text: a 4-byte big-endian length, then the bytes.
* Number: a field of 8 bytes, big-endian.
* List of numbers: a 4-byte count, then each number as a field.

No label starts with another label, and the first length byte is always zero. So two forms are never equal. All labels
start with `skynet-remote/`. In the table, *roles* means the two text fields `computer` and `phone`.

| Label | Fields | Use |
| --- | --- | --- |
| `computer-id` | computer key | SHA-256. The first 20 bytes in lowercase base32 are the computer id. |
| `phone-id` | device key, command key | The same, for the phone id |
| `pair/commitment` | computer nonce, computer key | SHA-256 |
| `pair/mac-key` | role that sends | HKDF info. Input: the secret. No salt. 32 bytes. |
| `pair/offer` | roles, computer versions, account, computer id, computer key, commitment | MAC with the key of the computer |
| `pair/request` | roles, computer versions, phone versions, chosen version, account, computer id, computer key, commitment, phone name, device key, command key, phone nonce | MAC with the key of the phone |
| `pair/transcript` | the fields of `pair/request`, computer nonce | Used in the next three |
| `pair/reveal` | transcript | MAC with the key of the computer |
| `pair/result` | transcript, `allowed` or `refused` | MAC with the key of the computer |
| `pair/digits` | roles | HKDF info. Input: the secret. Salt: SHA-256 of the transcript. 8 bytes, as a big-endian number modulo 1,000,000, with zeros in front. |
| `session/transcript` | roles, computer versions, phone versions, chosen version, computer id, phone id, computer key, device key, command key, session id, computer one-time key, phone one-time key | Used in the next two |
| `session/signature` | role that signs, transcript | ECDSA |
| `session/traffic-key` | role that sends | HKDF info. Input: the ECDH result. Salt: SHA-256 of the transcript. 32 bytes. |
| `session/message` | role that sends, chosen version, versions of the sender, computer id, phone id, session id, counter, type, size | Authenticated data of the cipher |
| `direct/answer` | challenge, computer id, phone id, TLS key hash | ECDSA |
| `server/register` | server challenge, computer id, desktop link id | ECDSA of the computer key. The computer proves its key to the server, not to a phone: `backend/core/remote_control/registry.py`. |
| `server/signal` | computer id, desktop link id, type, chat id, event id, each phone id to skip | ECDSA of the computer key over a push signal, for the server: `signal_message` in `backend/core/remote_control/protocol.py`. |

## Strict JSON

Both decoders must accept the same texts. `strict_json` in the vectors tests this.

* Exactly the named fields, each one once. No other text around the object.
* Values are objects, lists, text and whole numbers from 0 to 2^53 - 1. No `true`, `null`, sign, point or exponent.
* Bytes are base64url with no padding, and unused bits are zero.
* A version list has 1 to 16 numbers from 1 to 65535 that only go up.
* An account and a phone name are compared as bytes. Swift alone would call two Unicode forms equal.
* A phone name has 1 to 64 characters in NFC, with no control, direction or blank characters, and U+0020 as the
  only space. At least one character is not a space or a mark. The blank characters are all that Unicode shows as
  nothing (Default_Ignorable_Code_Point, also with no character yet) and U+2800. The phone cleans the name. The computer
  refuses a name that is not clean.

A message with two faults is always refused, but the two sides can give different codes for it.

## Pairing

The computer makes a secret of 16 random bytes. It shows it in one of two forms:

* QR code: `skynet-pair:1:<computer id>:<secret>`. The `1` is the version of this text.
* For typing: the secret in groups of 4. Case, spaces and dashes do not count. `O` is `0`, and `I` and `L` are `1`.

The secret is in Crockford base32, 26 characters. The last 2 bits are zero.

| # | Message | From | The receiver checks |
| --- | --- | --- | --- |
| 1 | `pair.offer` | computer | MAC, the id is made from the key, the id is the one in the QR code, own account, keys differ, common version |
| 2 | `pair.request` | phone | MAC, own account, own computer id, own commitment, keys differ |
| 3 | `pair.reveal` | computer | MAC, the nonce fits the commitment |
| 4 | `pair.result` | computer | MAC, the decision, then what the person said about the digits on the phone |

After message 2 the computer shows the phone name and the digits, and asks "Allow". After message 3 the phone shows
the same digits. The computer gets a `PairedPhone` only from `allow()`. The phone gets a `PairedComputer` only from a
correct `allowed` and the confirmation below. Before that, no object exists that a caller could store.

**Rule for the phone screen.** A QR code names the computer. A typed code does not. So after a typed code the phone
must ask the person: "Do both screens show the same digits?" The answer goes to the last step, `finish`:

| Code | Person said yes | Person said no | Not asked |
| --- | --- | --- | --- |
| Typed | paired | `digits_not_confirmed` | `digits_not_confirmed` |
| QR code | paired | `digits_not_confirmed` | paired |

`digits_not_confirmed` ends the pairing on the phone and gives nothing to store. The screen must never answer "yes" for
the person. The computer can already have the phone then, so the screen tells the person to remove the phone there.

**Why the nonce comes in two parts.** Someone who saw the code knows the secret. If they also control the server, they
could try many keys and nonces until both screens show the same 6 digits. That needs about a million tries, which is
fast. So the computer first sends only a hash of its nonce, and shows the nonce after the phone chose its own values.
Now each side is fixed before the digits can be known. One pairing gives one chance in a million, and a new chance
needs a new code entry by the person.

```text
computer:  waiting --valid request--> asking --allow / refuse / 5 minutes--> ended
           waiting --5 minutes / 5 wrong MACs / correct MAC with a wrong value--> ended
phone:     start --offer--> requested --reveal--> compared --result--> ended
           any error or 5 minutes in a step --> ended
```

A request with a correct MAC uses up the secret, also when another check then refuses it. A wrong MAC, or a request
with no common version, is a wrong try. Text that is not a request is not a try. The computer can send the same offer
again while it waits.

If message 4 is lost, the computer has the phone but the phone does not have the computer. The person pairs again.

## Session

| # | Message | From | The receiver checks |
| --- | --- | --- | --- |
| 1 | `session.hello` | computer | paired computer id, own phone id, common version, keys differ |
| 2 | `session.answer` | phone | session id, keys differ, signature of the device key |
| 3 | `session.finish` | computer | session id, signature of the computer key |

**Why message 1 has no signature.** The phone sends no content before message 3 is correct: it has no session object
before that. The signature in message 3 covers all of message 1 and the fresh one-time key of the phone. So a changed
or old hello fails there. A false hello can only make the phone sign an answer that the real computer refuses.

A one-time key that equals another key of the session is refused, so nobody can send a key back. A one-time key from
another session fails, because both signatures cover both one-time keys and the session id.

After message 3 both sides send `session.message`. The receiver accepts a counter only if it is higher than the last
one that it accepted. It tells how many messages are missing, because a route can lose some. A refused message changes
nothing, so one bad byte from a server does not end the session.

```text
computer:  start --hello--> waiting --correct answer--> open --close / 24 hours / removed--> ended
phone:     start --answer--> waiting --correct finish--> open --close / 24 hours--> ended
           any error or 60 seconds in the handshake --> ended
```

**Versions.** Both lists are in each MAC and signature. Both sides choose the highest common version. With none, the
error names the side whose newest version is older. The offer and the hello must keep their form in later versions, or
an old app cannot name the older side.

## Direct connection

A paired phone can connect straight to the computer over a private network. The computer opens one TLS WebSocket port.
This step only proves who is there. After it, the session above runs in the same way as through the server: the
computer sends `session.hello` as the next message.

The phone gets the addresses, the port and the TLS key hash (`certificate_pin`) from the computer through an open
session, with the command `route.addresses`. So the first pairing needs the server. The answer is `failed` with the
reason `no_address` while no port is open.

| # | Step | From | The receiver checks |
| --- | --- | --- | --- |
| 1 | TLS 1.3 | both | The phone makes SHA-256 of the SubjectPublicKeyInfo (DER) in the certificate and compares it with the stored hash. It ignores all other parts of the certificate. If the hash is different, it ends the connection and signs nothing. |
| 2 | WebSocket request | phone | The computer checks the form below |
| 3 | `direct.challenge` | computer | 32 random bytes, new for each connection |
| 4 | `direct.answer` | phone | paired phone, signature of the device key |

```text
{"kind":"direct.challenge","challenge":"<32 bytes>"}
{"kind":"direct.answer","phone_id":"<phone id>","signature":"<64 bytes>"}
```

The phone signs `direct/answer`. The *TLS key hash* in it is the hash that the phone calculated in step 1. The
challenge makes an old answer useless. The computer id and the TLS key hash make an answer useless on another computer
or through a caller in the middle. The phone sends nothing after the answer until `session.hello` comes: before that, the
small message limit can still apply.

**WebSocket request.** `GET /direct HTTP/1.1` with `Host: <address>:<port>`, exactly the address and port that the phone
connects to. No `Origin` header, no header twice, at most 20 headers and 4 KB. The answer has no compression and no
subprotocol. All messages are text.

**Refusal.** Each refusal looks the same: the connection ends with no HTTP answer, close frame or reason. An unknown
phone costs the same signature check as a paired one. So the phone cannot know why it was refused. It uses the server
route then.

| Limit | Value |
| --- | --- |
| TLS, request and answer together | 5 seconds |
| Connections that did not answer yet | 10 |
| Tries for each address | 5 a minute. A correct answer does not count. |
| Message before the answer is correct | 4 KB |
| Message after it | 256 KB (262,144 bytes) of text, which is a body of 190 KB |
| Silence | a ping after each 10 seconds, the end after 30 seconds, on both sides |
| Data that a caller does not read before its proof | 16 KB, then the end |
| Messages that the phone does not read | 20 MB, then the end. The largest answer has 64 parts, which is 16 MB. |
| Connections of one phone | 1. A new one ends the old one. |

**Silence.** A phone can leave the network with no close frame. So both sides send WebSocket pings and close a
connection on which nothing came for 30 seconds. Then a phone that is gone does not count as following a chat, and its
push signals go out again.

* **Computer.** After 10 seconds with nothing from the phone it sends a ping, and again after each 10 seconds. It
  answers each ping of the phone. Each byte from the phone is a sign of life. After 30 seconds without one it ends the
  connection with no close frame. The time in which the computer slept counts too.
* **Phone.** It sends its own ping each 10 seconds while the connection is open, and also answers the pings of the
  computer. A pong and each message are a sign of life. After 30 seconds without one it closes the connection and
  connects again, or uses the server route.
* `URLSessionWebSocketTask` answers a ping by itself, but it does not tell the app that a ping came. So the app cannot
  use the pings of the computer as a sign of life. It must call `sendPing`, and count the pong that the handler gets.
  An app in the background sends no ping, so the computer ends the connection after 30 seconds. When the app comes
  back, it sends a ping at once and does not wait for the 30 seconds.

**Address and port.** Only a private IPv4 address (RFC 1918) of a real Ethernet or Wi-Fi adapter, and an address in
`100.64.0.0/10` of the Tailscale adapter. Never all addresses at one time. The first port is 28417. If it is taken on one
address, all addresses use the next free port. The caller must have a private address too, and on the address of
Tailscale an address of Tailscale: a router can send callers from the internet to a private address. When the addresses
change, connections on the other addresses stay.

**List of removed phones.** The computer gets the full list from the server at each connection to it. If the last list
is 24 hours old, or if none came since the app started, the computer runs no command on this route. Each one gets
`server_needed`, and is not in the log, so the same command id works later or on the other route. This rule comes before
the log: also a known command id and `command.status` get `server_needed` here. So this code does not say that the
command never ran. The phone asks again on the server route with the same id. The connection stays
open for these answers, but it sends no more events. A new session gets the lowest limits and no folder names in
`remote.ready`. After the next list the computer ends a connection that missed something, and the phone connects again.
On an open connection the computer reads the list again each hour, and each list starts the 24 hours again.

**AI consent.** Only the server knows the AI consent of the person. So the computer runs no command with the mark
`consent` (see the message list) on this route. Each one gets `server_needed` with the reason `consent`, also a command
id that the log knows. It is not in the log, so the phone sends the same command with the same id on the server route,
and it runs one time. The phone can also send each marked command on the server route at once. All other commands and
the events stay on the direct route, and the connection stays open. The phone sends one command in one message here, so
the computer checks each command alone. Without a fresh list of removed phones the reason is empty: then all commands
need the server.

**Two routes.** The log of command ids is the same for both routes. One command id runs one time.

**Key and certificate.** P-256. The private key is in the encrypted vault. The certificate has the name `localhost`,
fixed dates and serial number 1 on each computer.

| Threat | Control | Test in `backend/core/local/tests/test_remote_local_listener.py` |
| --- | --- | --- |
| Someone in the network finds the port | No name, version or reason. Only a paired device key passes. | `test_wrong_callers_all_see_the_same`, `test_plain_requests_get_nothing` |
| Someone records an answer or stands in the middle | Challenge, computer id and TLS key hash are signed | `test_old_answer_does_not_work_again`, `test_invalid_vector` |
| A web page or a changed DNS name uses the port | `Origin` and another `Host` are refused | `test_other_request_is_refused` |
| A caller tries to use up the computer | The limits above | `test_slow_caller_is_closed`, `test_ten_unknown_callers_at_most`, `test_sixth_try_in_a_minute_is_dropped` |
| Someone has a lost phone | A removal closes the connection in 1 second, and waiting messages are not read | `test_removal_closes_the_socket_within_a_second`, `test_message_that_waits_is_lost_after_a_removal` |
| A phone that was removed on the web while the computer had no internet | After 24 hours the computer runs no command on this route | `test_old_list_of_removed_phones_stops_the_direct_route` |
| A phone sends new content to a model without the AI consent | The computer refuses each command with the mark `consent` on this route | `test_command_that_needs_the_consent_runs_only_through_the_server` |
| The port is open in a wrong network | The choice of adapters is an allow list. A caller with a public address is dropped before TLS. | `test_only_private_addresses_of_real_adapters`, `test_only_private_callers`, `test_caller_from_outside_is_dropped_before_tls` |
| A phone is gone with no close frame | The silence limit on both sides | `test_silent_phone_gets_pings_then_the_end`, `test_phone_that_walked_away_does_not_follow` |

What these controls do not stop:

* A router that sends callers from the internet to the port and gives them its own private address. Such a caller still
  needs the key of a paired phone.
* A phone that was removed on the web can use the direct route until the computer gets the list, for 24 hours at most.
  A removal on the computer works at once.
* The port is open on each private network that the computer joins, also in a hotel or a café.
* A caller who knows this contract can see that the port is this listener. The TLS key stays the same, so such a caller
  can also recognize the same computer in another network.
* Someone in the same network can use up the 10 places or the tries. Then the phone uses the server route.

## Limits

| Limit | Value |
| --- | --- |
| Pairing secret | 5 minutes, one use, 5 wrong tries |
| Question "Allow", and each step on the phone | 5 minutes |
| Session handshake | 60 seconds |
| Session | 24 hours from the start of the handshake |
| Message body | 190 KB (194,560 bytes), so that a sealed message stays below 256 KB |
| Message text | 256 KB (262,144 bytes); a pairing or handshake message 8 KB |
| Account | 1 to 256 bytes |
| Message type | 1 to 64 characters from `a-z`, `_` and `.` |

Each time limit uses a monotonic clock and the wall clock, and ends when one of them reaches it. A monotonic clock can
stop while a computer sleeps, and a person can set a wall clock back.

## Message list

`COMMANDS` in `protocol.py` is the one table: the type of each command, its group, its key, the ids that it needs, its
body and its result. The limits, the relay and the handlers import it. `protocol.schema.json` shows every field. A
test compares the Swift list with it.

| Column | Meaning |
| --- | --- |
| `group` | The limit on the computer that holds for the command. A group that is off gives `not_allowed`. A group that is not built gives `not_supported`. `command.status` has an empty group: no limit holds for it. |
| `key` | `device` signs with no question. `command` needs Face ID or the passcode. The computer refuses the other key with `wrong_key`, in both directions. |
| `work` | The command starts or continues work, so the mode limit holds for it. |
| `consent` | The command sends new content to a model, so the server first checks the AI consent. The computer refuses it on the direct route with `server_needed` and the reason `consent`. |
| `rate` | How the relay counts the command. `parts` is for `attachments.part`, `files.read` and `terminal.input`, which come many at a time. All others are `commands`. |

**Form.** The plaintext in a session message is a head line in JSON, one line feed, and the body in JSON. The type is in
the readable header of the session. It must be the same as the type in the head, which the signature covers. The
strict JSON rules above hold for commands, and a body can also have `true` and `false`. The phone ignores a field or an
event that it does not know, so that a newer computer can add one.

| Message | From | Head |
| --- | --- | --- |
| a command type | phone | `type`, `command_id`, `counter`, `expires_at`, `chat_id`, `turn_id`, `call_id`, `signature`. An id that is not used is empty. |
| `remote.ready` | computer | none. The body has the time of the computer, the app version, the limits and the features. It is the first message. |
| `remote.result` | computer | `command_id`, `type`, `code`, `reason`, `message`, `repeated` |
| `remote.events` | computer | `sequence`, `signature` |

**New fields inside one version.** The computer refuses each field that it does not know. So a new optional field of a
command has a feature name, and `features` in `remote.ready` lists the names that the computer reads (`FEATURES` in
`protocol.py`). The phone sends the field only when the name is there. In Swift, `RemoteCommand` takes the name and
`RemoteChannel` throws `updateComputer` if the computer does not list it. A field that a command cannot work without
needs a new version. The list is empty now. A new optional field of an answer needs no name: an older phone does not read
it, and a newer phone takes a missing field as "not known". So a value of an older field never gets a new meaning.

**Parts.** Each message from the computer goes in 1 to 64 parts. A part is its number (4 bytes, big-endian, from 1), the
count (4 bytes), and the bytes. The parts of two messages never mix. A command has no parts.

**Sizes.** The relay and the direct port take at most 256 KB (262,144 bytes) for one encrypted text. Base64 adds a
third, so the limits before the encryption are lower:

| What | Limit |
| --- | --- |
| Plaintext of one session message in this list, also one part | 190 KB (194,560 bytes). Its encrypted text is below 256 KB with the longest header. |
| Body of a command, in bytes of its JSON | 188 KB (192,512 bytes) |
| Raw bytes of a file in one `attachments.part` or one answer of `files.read` | 128 KB (131,072 bytes), as base64url in `data` |

The limit in bytes is the real limit of a command. The limit of a single text in the schema counts code points, and a
body can be too large while each text is inside its own limit. Then `RemoteCommand` in Swift throws `tooLarge` when the
screen makes it, before anything is signed. The computer answers `too_large`.

An answer or a batch of events has at most 64 parts, about 12 MB. The schema cannot say this, so a handler cuts a long
text before that and says so in its field (`truncated`, `cut`, `skipped`). An answer that is larger goes out as the
failure `too_large`. A batch that is larger is not sent.

**Signed bytes.** These labels follow the rules of the canonical bytes above:

| Label | Fields | Use |
| --- | --- | --- |
| `message/command` | version, computer id, phone id, session id, counter, expiry, command id, type, chat id, turn id, call id, SHA-256 of the body | ECDSA of the phone |
| `message/events` | version, computer id, phone id, session id, sequence, SHA-256 of the body | ECDSA of the computer |
| `message/approval` | kind, tool, title, detail, reason, arguments, folder id, folder name, session warning, subagent id, subagent name (both empty with no subagent), count of choices, each choice | SHA-256, the request hash |
| `message/content` | type, chat id, turn id, call id, SHA-256 of the body | SHA-256. It tells if a repeat has the same content. |

The two hashes of the body cover its exact bytes. Nobody writes the JSON again, so number forms and Unicode cannot
change a hash.

**Refused fields.** No command has a field for a provider key, password, token, sign-in command, raw folder path or
sandbox switch. A test walks all schemas and fails for such a name. A second test lists each free text of a command. All
of them are for people, models, a search or the terminal. Each other text has a strict form. A folder, account and saved key is an opaque id. It
cannot have `/`, `\`, `.`, `:` or `@`. The id of a task can have `/`, because the programs make it; the handler finds it
in the tasks of the chat and never uses it as a path. A `path` is a place inside the project: no start at a root, drive or home folder,
no `.` or `..` step, no backslash and no colon. No step ends with a dot or a space, and no step is a device name of
Windows, because Windows reads such a path as another file. The handler must still check links. Only the `path` of
`changes.diff` has a wider form, with no start at the root and no `.` or `..` step, because a chat can change a file with
such a name. The handler looks it up in the chat's own records of the changes and opens no file. The name of a file to send has no
separator, colon, control, format or blank character, no space or dot at its end, and is no device name of Windows.

**The changes of a chat.** A row of `changes.list` comes from an edit tool of the chat, or it has `during_turn`. Such a
file changed while the chat worked, and no edit tool reported it. A command, the person or another chat can be the
author, so the phone never names one. It has `note` `no_diff`, because the computer stores no content. `compared` tells
that the computer looked at the Git state of the folder before and after each turn of the chat. Without it, changes of
commands can be missing. Ignored files, and files of a repository inside the repository, are never in the list.

**The address of a Git remote** has no user part after `://`, not even `git@`, because that part can be a token. The
handler removes it before it sends a status. If this module refuses an answer of a handler as `malformed`, the caller
sends the code `failed`, so that the phone never waits for nothing.

**Patterns.** Read each `pattern` in the schema with the Unicode flag (`u` in JavaScript), as JSON Schema says.

**No null.** An optional field that has no value is absent. It is never `null`.

### Time and repeats

* `remote.ready` has the time of the computer. The phone adds the time that passed on its own steady clock, and 60
  seconds. So a wrong date on the phone does not matter. A server that delays a message only makes commands end earlier.
* Each command has a counter that only goes up in a session. A lower one is `replayed`.
* A command id is 16 random bytes. The computer stores it before the work starts. `CommandLog` is the interface of the
  store, and `earlier_result` decides.

**Order of the checks:** session and counter of the text, signature, counter of the command, a time that is too far
away, form, then the log, then the 60 seconds, then the limits. `ComputerChannel.read` returns a late command as `ExpiredCommand`. It has no body and
no chat, so nobody can run it. `earlier_result` never returns `None` for it.

| The id is | In time | Too late |
| --- | --- | --- |
| new | Do the work, then store the result | `expired`. No work, and no entry in the log. |
| known, and the content is the same | The first result, with `repeated` true. The store keeps the code, the reason and the ids. It can drop the rest, so the body can miss fields. | The same |
| known, and the content is not the same | `command_changed` | The same |
| known, and the work still runs | `in_progress` | The same |
| known, and the app stopped before the result | `result_unknown`. The work does not run again. | The same |

**After a lost answer** the phone asks with `command.status` and the id of the command. The device key signs it, so it
asks the person nothing. `earlier_result` answers it from the log, before the limits. The question is not in the log.
A phone gets an answer only for its own commands.

| `state` | Meaning |
| --- | --- |
| `done` | It ended. With the code `ok`, `ids` has what it made. With `failed`, `reason` says what went wrong. A part of the work can have happened, for example a push that got no answer in time. After a stop of the app in the middle, `code` is `result_unknown`: the work can have happened. |
| `refused` | The computer did not start it. `code` and `reason` say why. The reasons `turn_running`, `other_turn` and `already_started` are here too, although their code is `failed`. |
| `running` | The work runs now |
| `not_known` | The computer does not have this command now |

A route can still bring a command to an older session. So `not_known` is final only 65 seconds after the phone made the
command: 60 seconds of the command and 5 seconds between the clocks. Before that, the phone asks again, and it does not
say "not sent".

The phone never sends a text or another change again without the person. The answer has no text of a chat.

To read a list again, the phone sends a new command id.

A store on the disk must not keep the content hash in the open. A short body, such as one typed key, can be guessed from
its hash. It keeps an HMAC of the hash, with a key that is not in the same store.

### Approvals

The snapshot and the event `chat.approval` have exactly the fields that the phone shows and hashes. `arguments` is text:
the computer makes it one time, keeps it, and hashes the same text later. The phone shows each of these fields. It also
makes control and direction characters visible. The signature binds the chat, turn and call. The hash binds the rest.

A request can have 20,000 code points in title, detail, reason and arguments together. A larger one arrives cut, with
`complete` false. Then the Swift type refuses to make an approval, and the screen says "Approve this on your computer".
The computer refuses it too. Deny always works. It carries no text, because a text for the model needs the command key. Swift makes an approval only from the request, never from a free hash.

`check_approval` runs under the lock of the waiting requests, together with the answer. So the first answer wins. The
others get `not_waiting`, and the event `chat.answered` with the name of the device that answered.

### Events and snapshots

* The number of a batch goes up by 1 in the session, over all chats. A changed batch is `bad_signature`.
* A route can bring a text two times, or late. The receiver drops a repeated batch, and each session message with a
  counter that is not higher than the last one, with no error and no answer: `receive` gives `nil`, and
  `ComputerChannel.read` gives `None`. So a result can be lost with no error. The phone asks with `command.status` for
  each command that has no answer.
* After a gap or a wrong order, all is `events_missing`. The phone opens a new session and follows the chat and the list
  again from the last event id that came before the gap. So no event is lost, and none is applied two times. An event
  with no id has a complete state, so it can come again.
* A chat and the chat list work in the same way: first the state with the id of its last event, then the events after it.
* `folder_path` of a chat is the way from the approved folder `folder_id` to the folder of the chat, after links. It is
  empty when they are the same folder. A path in an answer starts in the folder of the chat, but a file command reads
  from the approved folder, so the phone joins the two. With no `folder_path`, as from an older computer, the phone
  opens no path of an answer: it could be another file.

| | State | Live events after an id | Events |
| --- | --- | --- | --- |
| Chat | `chats.open` | `chats.follow` with `log_id` and `after` | `chat.*` |
| Chat list | `chats.list` | `chats.follow_list` with `after` | `list.changed` (also for a new chat), `list.removed` |

* **Replay limit.** A follow gets the events after the id only up to 500 events and 512 KB (`can_replay`). Above that it
  gets a snapshot and no replay. The computer joins text pieces that wait for a slow phone. Above the same limit it drops
  the waiting events of that phone and sends a snapshot.
* **Removed chats.** `chat.removed` goes to a phone that follows a chat which it may not see any more. `list.removed`
  goes to each phone that follows the list. The phone deletes the stored text of that chat. `chats.list` is complete over
  all its pages: a chat that is on no page is gone. A chat that is only not on this page (`next_cursor`) is not gone.

* When the id is gone or the log is new, the result of the follow command has a new `snapshot`, and the events continue
  from it. If this happens later, the event `chat.snapshot` or `list.snapshot` has it. Event ids must not repeat after a
  restart of the app.
* **After a restart of the app** nothing that was open is still open. The snapshot has `ended` with the turn, `lost` and
  `app_restarted`, and no `turn`. No approval or question waits. In the history they have `"outcome": "expired"` and the
  same reason. A task that ran has the state `lost`. No chat is `working` or `needs_you`. The queue is held.
* A phone follows one chat at a time, and the list. A new `chats.follow` ends the one before it.
* **Seam to the chat stream contract.** `data` in `chat.event`, in a message and in `turn` is the JSON text of the chat
  stream contract. This module carries it as text and never reads it. The app gives `data` of `chat.event` to the
  reducer of that contract. For the approval and question cards it uses `chat.approval` and `chat.question`, and not the
  matching events inside `data`.
* The push signal goes to our server and is not encrypted. It has a type, the opaque chat id, the event id and the ids
  of the phones that follow the chat now and need no push. `answered` has the event id of the earlier `needs_you`, so
  that its notification goes away on each phone. The body also has `signature`, see `server/signal`.

**Size of a snapshot**, measured with 50 messages of one length:

| Characters in each message | English | Hebrew |
| --- | --- | --- |
| 1,000 | 53 KB, 1 part | 92 KB, 1 part |
| 4,000 | 200 KB, 2 parts | 356 KB, 2 parts |
| 20,000 | 981 KB, 6 parts | 1,762 KB, 10 parts |

The encrypted text is about one third larger.

### Meaning of some commands

* **`chats.send`, `chats.queue` and `chats.steer`.** `send` starts a turn. During a turn it is refused with the reason
  `turn_running`, and the phone keeps the text. `queue` puts the text at the end of the queue. With no turn and a queue
  that is not held, it starts at once and gives a `turn_id`. `steer` puts the text into the running turn.
* **`chats.stop`, `chats.steer` and `chats.send_queued` during a turn name their turn.** If another turn runs, they are
  refused with the reason `other_turn`, so a late stop cannot end the next turn. `stop` gives `stopped` only when no process of the turn lives.
  If the CLI does not end, it gives `stopping` until the CLI ended or failed.
* **Queue.** The snapshot and the event `chat.queue` always have the full queue. `held` is true after a stop, an error or
  a restart of the app. Then nothing starts until `chats.resume_queue` or `chats.send_queued`. A new `chats.send` runs and
  leaves the queue held. A message keeps the settings of the moment when the person sent it. The computer checks the
  limits again when it starts. If they refuse it, it stays in the held queue with a `problem`.
  * `chats.edit_queued` replaces the text. With `media_ids` it also replaces the files. Without them the files stay.
    The text is from the phone now, so `from_device` becomes the phone.
  * **Mode limit.** For `chats.edit_queued` and `chats.send_queued` the computer checks the mode of that message against
    the limit of now, also when the message is from the computer or from another phone. `chats.resume_queue` is refused
    when any waiting message has a wider mode. The code is `not_allowed`, and the queue stays held.
  * `chats.take_back` removes a message and gives back its text and files. When it began, the reason is
    `already_started`. This is also true for the other commands with a `queued_message_id`.
    The file ids go only to the phone that sent the files, also after another phone edited the text.
  * `chats.send_queued` starts one message now. During a turn it steers this turn, and the head must have its id.
* **Device key.** It also signs what only ends something or reads again what the phone already had: `chats.stop`,
  `chats.deny`, `command.status`, `tasks.stop`, `attachments.cancel`, `terminal.end`, `terminal.follow` and `controls.read`. So a person
  can always stop, and a reconnect does not ask for Face ID.
* **`new_chat.start`.** `client_turn_id` names the chat. A second start with the same id, also in another command,
  returns the first chat. If the first start made no chat, the id is free, also with another text. The answer comes
  only when the chat exists. Before that, `new_chat.progress` says `clone` or `start` for this id.
* **`client_turn_id` here is not the id of the chat stream contract** (`contracts/README.md`), and it has the form of
  every id here. The computer never gives it to the chat route of the server. In `chats.send` and `chats.queue` it starts
  nothing one time only: a repeat there is the same command id. A random id of the stricter form fits both contracts.
* **Capabilities.** `steer` of a CLI says what a text into the running turn does there: `into_turn`, `stops_tool` (it
  ends the present tool first) or `none`. `models_state` is `loading` or `unknown` when the list of models is not
  complete. `images` of a model is absent when the computer does not know it.
* **`controls.read`** gives the present choices of a chat and the models that its CLI or agent can change to.
* **Files to send.** `attachments.begin` gives a `transfer_id`. `attachments.end` gives a `media_id`. `chats.send`,
  `chats.queue`, `chats.edit_queued`, `chats.steer` and `new_chat.start` name at most 10 `media_ids`. `attachments.cancel` stops a transfer. The chat is
  optional in this group, because a file for a new chat comes before the chat.
* **Files to read.** `files.list` gives `next` when more entries exist. The phone sends it back as `after`.
  `files.read` starts at `offset` in raw bytes and gives `next` when more bytes exist. The phone sends the `version` of
  the first answer with each later part. `cut` is true when the computer does not give the rest of a large file.
* **Terminal.** `terminal.open` with a `folder_id` starts a terminal. With a `terminal_id` it opens one again, also after
  5 minutes with no input: the command key shows that the person is there. `position` counts code points from the start
  of the terminal to the end of `data`, and the phone sends the last one back to continue. `skipped` is the number of
  code points before `data` that are gone. If it is not 0, the screen shows "output skipped".
  `terminal.follow` continues after `position` with the device key, for a reconnect. It does not unlock input. After a
  gap, `modes` can have the control characters that set the terminal modes of now, such as the full screen. The view
  gets them before `data`. `shell_id` names the shell. `terminal.input` must have it. If another shell runs now, the
  reason is `other_shell`, and positions of the old shell mean nothing.
* **Git.** `folder_path` of a status is the way from the approved folder to the repository. The paths of the status start
  in the repository, so the phone joins the two to open a file. Without it, the phone opens no file.
  Each command that writes has the folder, branch, commit and `remote_key` from the status. `git.commit` also
  has the hash of each file. `git.make_branch` makes the branch and switches to it. `git.commit` gives the id of the new
  commit. `git.open_pull_request` gives the pull request. `git.diff` gives the change of one file with the hash from
  the status. If something changed since the status, the
  reason is `changed`, and the refusal has the new `status` in its body. Pull, commit, switch
  and make a branch are refused with `agent_works` while an agent works in the folder. A refusal has a fixed reason and
  our own text. It never has the output of Git or of a hook.

## Error codes

`Code` in `protocol.py` and `RemoteControlError` in Swift have the same list. A test compares them. With no common
version, the code names the older side: `update_phone` ("Update Skynet on your phone") or `update_computer` ("Update
Skynet on your computer"). A handler puts its own short code, such as `branch_exists`, in `reason` with the code
`failed`, and its plain text in `message`. A reason has only `a-z` and `_`. `REASONS` in `protocol.py`, also in
`protocol.schema.json`, lists the reasons that a phone knows. In the `files` group, `changed` means that the file has
another version now. A limit of the computer is the code `not_allowed`.

## What the caller must do

* Give each value from `ComputerChannel.read` that is not `None` to `earlier_result` first, then to the limits, then to
  the handler. Store a refusal of the limits as its result. Answer a `CommandRefusedError` with its code. A text that is no command
  gets no answer.
* Send the texts of one channel in the order in which they were made.
* Take the account from the own sign-in, never from a message. Remove the pairs of an account when it signs out.
* On the phone, follow the rule for the phone screen above.
* On the computer, answer `is_paired` from the current list. The module asks before each use of a session. A removed
  phone, or a phone with changed keys, must give `False`.
* Call `close` when a connection ends.
* The owner of the connection, on both sides, calls `is_expired` (Swift: `isExpired`) once a minute and after the device
  wakes. It drops the keys when the 24 hours are over. The module refuses later use anyway, but it has no timer, so
  without this call an idle session keeps its keys.
* If the phone gets `wrong_computer` or `bad_signature`, send nothing in that session and start a new one with growing
  delays. A bad server can cause these errors for a computer that did not change, so one error proves nothing. After 5
  in a row, say that the computer cannot prove that it is the paired one, keep the pairing, and offer to pair again.
* Store the Secure Enclave keys and the paired computers on this device only, never in iCloud.

## What no control here stops

* A program that already controls the user of the computer. It can read the computer key and act as that user.
* A server that drops, delays or stops messages. The receiver sees a gap only when a later message arrives.
* A server that sees who talks to whom, when, and the type and size of each message.
* A person who chooses "Allow" and does not compare the digits.
* Python cannot erase memory. `close` drops the last reference to a key, but a copy can stay in memory for a time.

We expect that a Secure Enclave key does not move to a new phone with a backup. Then the person pairs again. This is
not tested.

## Make and check the vectors

All keys in the vectors are test keys. The files hold no private key and no derived key. Both languages make each
private key from its name: a zero byte, then the first 31 bytes of SHA-256 of `skynet-remote TEST ONLY <name>`. The
pairing secret is only in the QR text and the typing code. Python signs them with RFC 6979, so a new run gives the same file. Swift uses
random numbers in a signature, so a new run changes the signatures in the two Swift files.

```bash
cd backend
PYTHONPATH=. uv run --extra dev python ../contracts/remote-control/generate_vectors.py
PYTHONPATH=. uv run --extra dev python ../contracts/remote-control/generate_direct_vectors.py
PYTHONPATH=. uv run --extra dev python ../contracts/remote-control/generate_protocol_vectors.py
uv run --extra dev pytest core/remote_control -q
uv run --extra dev pytest core/local/tests/test_remote_local_listener.py -q

cd ../ios/Packages/SkynetCore
WRITE_SWIFT_VECTORS=1 swift test    # writes the two Swift files; run the Python tests after it
swift test
```

`just ios-check` runs the Swift tests with CryptoKit, so CryptoKit reads what Python made. For the other direction, run
the block above on a Mac: there `WRITE_SWIFT_VECTORS=1 swift test` writes the file with CryptoKit, and the Python tests
read it.

**Keys on a real iPhone.** Open `RemoteKeyCheckView` in a debug build. The device key must sign with no question. The
command key must ask for Face ID. Copy a line from the screen and check it. No error means that Python accepts it:

```bash
cd backend && uv run python -c '
import sys
from core.remote_control.pairing import verify_signature
key, signature = (bytes.fromhex(text) for text in sys.argv[2:4])
verify_signature(key, signature, b"skynet-remote TEST ONLY key check")
' device <key> <signature>
```
