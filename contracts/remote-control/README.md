# Remote control: pairing and encrypted sessions

A phone can steer chats that run commands on a person's computer. This contract lets the two devices trust each
other's keys and encrypt between them. The server between them is not trusted. The module has no network, storage or
screen code, and it does not know which route carries a message.

| Side | Code |
| --- | --- |
| Computer | `backend/core/remote_control/pairing.py`, `session.py` |
| Phone | `ios/Packages/SkynetCore/Sources/SkynetCore/RemoteControl/`, keys in `ios/App/RemoteKey/` |
| Shapes | `pairing.schema.json` |
| Test vectors | `vectors/pairing.json` (made by Python), `vectors/pairing-swift.json` (made by Swift) |
| Direct connection | `backend/core/local/remote/local_listener.py`, `network_addresses.py`, `vectors/direct.json` |

## Threats and controls

Python tests are in `backend/core/remote_control/tests/`. Swift tests are in
`ios/Packages/SkynetCore/Tests/SkynetCoreTests/RemoteControl/`.

| Threat | Control | Test |
| --- | --- | --- |
| Someone takes the account | A sign-in alone gives no control. A phone must pair, and a person at the computer confirms it. | `test_no_allow_stores_nothing`, `test_sixth_try_is_refused`, `test_late_secret_is_refused` |
| Someone takes the phone session token | Each session and each command needs a signature from a P-256 key in the Secure Enclave. The keys cannot leave the phone. | `test_computer_refuses_a_bad_answer` (wrong phone). The command signature comes with the command list. The Secure Enclave needs the check on an iPhone below. |
| Someone takes the open phone | The command key asks for Face ID or the passcode when a computer is opened. This is valid for at most 5 minutes, also while the app stays open, and ends when the phone locks. Each approve asks again. So does each text in a chat that acts with no question. The computer or web can remove the phone at once. | `test_removed_phone_is_refused`. The Face ID part needs the check on an iPhone below. |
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

## Strict JSON

Both decoders must accept the same texts. `strict_json` in the vectors tests this.

* Exactly the named fields, each one once. No other text around the object.
* Values are objects, lists, text and whole numbers from 0 to 2^53 - 1. No `true`, `null`, sign, point or exponent.
* Bytes are base64url with no padding, and unused bits are zero.
* A version list has 1 to 16 numbers from 1 to 65535 that only go up.
* An account and a phone name are compared as bytes. Swift alone would call two Unicode forms equal.
* A phone name has 1 to 64 characters in NFC, with no control, direction or blank characters, and U+0020 as the
  only space. The blank characters are U+034F, U+115F, U+1160, U+17B4, U+17B5, U+180B to U+180D, U+180F, U+2800,
  U+3164, U+FE00 to U+FE0F, U+FFA0 and U+E0100 to U+E01EF. The phone cleans the name. The computer refuses a name that is not clean.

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

The phone gets the addresses, the port and the TLS key hash from the computer through an open session. So the first
pairing needs the server.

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
| Message after it | 352 KB of text, which is a body of 256 KB |
| Silent phone | a ping after 20 seconds, the end after 20 more |
| Messages that the phone does not read | 4 MB, then the end |
| Connections of one phone | 1. A new one ends the old one. |

**Address and port.** Only a private IPv4 address (RFC 1918) of a real Ethernet or Wi-Fi adapter, and an address in
`100.64.0.0/10` of the Tailscale adapter. Never all addresses at one time. The first port is 28417. If it is taken on one
address, all addresses use the next free port. When the addresses change, connections on the other addresses stay.

**Key and certificate.** P-256. The private key is in the encrypted vault. The certificate has the name `localhost`,
fixed dates and serial number 1 on each computer.

| Threat | Control | Test in `backend/core/local/tests/test_remote_local_listener.py` |
| --- | --- | --- |
| Someone in the network finds the port | No name, version or reason. Only a paired device key passes. | `test_wrong_callers_all_see_the_same`, `test_plain_requests_get_nothing` |
| Someone records an answer or stands in the middle | Challenge, computer id and TLS key hash are signed | `test_old_answer_does_not_work_again`, `test_invalid_vector` |
| A web page or a changed DNS name uses the port | `Origin` and another `Host` are refused | `test_other_request_is_refused` |
| A caller tries to use up the computer | The limits above | `test_slow_caller_is_closed`, `test_ten_unknown_callers_at_most`, `test_sixth_try_in_a_minute_is_dropped` |
| Someone has a lost phone | A removal closes the connection in 1 second, and waiting messages are not read | `test_removal_closes_the_socket_within_a_second`, `test_message_that_waits_is_lost_after_a_removal` |
| The port is open in a wrong network | The choice of adapters is an allow list | `test_only_private_addresses_of_real_adapters` |

What these controls do not stop:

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
| Message body | 256 KB (262,144 bytes) |
| Message text | 352 KB; a pairing or handshake message 8 KB |
| Account | 1 to 256 bytes |
| Message type | 1 to 64 characters from `a-z`, `_` and `.` |

Each time limit uses a monotonic clock and the wall clock, and ends when one of them reaches it. A monotonic clock can
stop while a computer sleeps, and a person can set a wall clock back.

## Error codes

Both sides: `malformed`, `too_large`, `bad_key`, `bad_mac`, `bad_commitment`, `bad_signature`, `bad_message`,
`wrong_account`, `wrong_computer`, `wrong_phone`, `wrong_session`, `wrong_state`, `reused_key`, `replayed`, `expired`,
`closed`, `session_full`, `update_phone`, `update_computer`. Only the phone: `bad_code`, `refused`,
`digits_not_confirmed`. Only the computer:
`used`, `too_many_tries`, `removed`.

## What the caller must do

* Take the account from the own sign-in, never from a message. Remove the pairs of an account when it signs out.
* On the phone, follow the rule for the phone screen above.
* On the computer, answer `is_paired` from the current list. The module asks before each use of a session. A removed
  phone, or a phone with changed keys, must give `False`.
* Call `close` when a connection ends.
* The owner of the connection, on both sides, calls `is_expired` (Swift: `isExpired`) once a minute and after the device
  wakes. It drops the keys when the 24 hours are over. The module refuses later use anyway, but it has no timer, so
  without this call an idle session keeps its keys.
* If the phone gets `wrong_computer` or `bad_signature`, send nothing and ask the person to pair again.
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
random numbers in a signature, so a new run changes the signatures in `pairing-swift.json`.

```bash
cd backend
PYTHONPATH=. uv run --extra dev python ../contracts/remote-control/generate_vectors.py
PYTHONPATH=. uv run --extra dev python ../contracts/remote-control/generate_direct_vectors.py
uv run --extra dev pytest core/remote_control/tests/test_pairing.py core/remote_control/tests/test_session.py -q
uv run --extra dev pytest core/local/tests/test_remote_local_listener.py -q

cd ../ios/Packages/SkynetCore
WRITE_SWIFT_VECTORS=1 swift test    # writes pairing-swift.json; run the Python tests after it
swift test
```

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
