# iOS App Store review

Material for TestFlight review and App Store review of the iPhone app
(SKY-1721). The owner has the Apple account, enters these answers and presses
submit.

Rules for this file:

- The repository is public. Put no address, login, password, phone number or
  code of the review account here. They go only in App Store Connect.
- **Owner confirms** marks a decision or a legal answer of the owner.
- **Check on the release build** marks a statement about the app. We compared
  this text with the app source in `staging` on 2026-12-29. We did not test a
  release build. Check each mark on the build that you submit.
- **In the source** marks a statement that the source confirms. Check it again
  only if that code changes.
- A statement goes in the review notes only after its mark is resolved.
- Keep screenshots and videos outside the repository.

We read the Apple pages on 2026-12-27. Read them again before you submit:
[guidelines](https://developer.apple.com/app-store/review/guidelines/),
[privacy labels](https://developer.apple.com/app-store/app-privacy-details/),
[age ratings](https://developer.apple.com/help/app-store-connect/reference/age-ratings-values-and-definitions/),
[encryption documents](https://developer.apple.com/help/app-store-connect/reference/app-information/export-compliance-documentation-for-encryption),
[screenshots](https://developer.apple.com/help/app-store-connect/reference/screenshot-specifications/),
[version fields](https://developer.apple.com/help/app-store-connect/reference/platform-version-information/).

## 1. Decisions and blockers

Resolve each row before the first external TestFlight build.

| # | Item | Who |
| -- | -- | -- |
| 1 | Minimum age. Both legal pages now use 18. The privacy page said 16 before. The terms say "at least 18 years old, or the age of majority in your jurisdiction". The words after "or" can permit a lower age in some places. Confirm 18, and decide if these words must go. Ask a lawyer if age laws need the Declared Age Range API. | Owner confirms |
| 2 | The privacy page describes the iPhone app. The owner decided on 2026-12-29 to publish it before the app release. | Done |
| 3 | The privacy page said that Skynet never writes to GitHub. The text now says when Skynet writes, and with whose approval (`legal.privacy.github_data.b1`). | Done |
| 4 | Encryption answer (section 5). | Owner confirms |
| 5 | EU trader status (section 6). | Owner confirms |
| 6 | Support answers a report in a stated time. No time exists yet. | Owner confirms |
| 7 | Support URL. Apple wants a page with real contact information. No such page exists. `/terms` and `/privacy` show an email address, but they are not support pages. | Owner confirms |
| 8 | Retention of crash reports. The privacy page names no number, because the Sentry plan sets it. Read the period in the Sentry plan. | Owner confirms |
| 9 | The privacy manifest lists only Crash Data (`ios/App/Resources/PrivacyInfo.xcprivacy`). Section 3 lists more types. Make them agree in a separate change. | Open |
| 10 | The camera text (`NSCameraUsageDescription` in `ios/project.yml`) names only the pairing code. The camera also takes photos to attach to a computer chat. Correct the text in a separate change. | Open |
| 11 | A run that another person shared can cause a notification and can open in the app. Decide the answer for User-Generated Content (section 4) and the sentence in the review notes (section 7). | Owner confirms |

The privacy page also makes these statements about the app. A checked box
means that the source confirms it. Test the open boxes on the release build or
on the production server:

- [x] Sign-out, removal of the phone, account deletion and an answer from
      Apple that the token is not valid each delete the device token
      (`backend/core/api/routers/notifications.py`, `desktop_link.py`,
      `backend/core/notifications/apns.py`).
- [x] After 30 days without use, or 365 days, the server sends nothing. It
      deletes the token before the next send.
- [x] A notification has no prompt, answer, code, command or error text
      (`backend/core/notifications/catalog.py`).
- [x] The app sends a report only for a crash. A filter keeps only permitted
      technical fields (`ios/App/Telemetry/CrashReportFilter.swift`).
- [ ] Cause a test crash on the release build. Read the report in Sentry.
- [x] The server refuses new AI work from a phone with no consent
      (`backend/core/api/phone_auth.py`). The person can take consent back in
      the Account tab. The server then deletes the consent record.
- [x] The relay content ends after 10 minutes. The production cache keeps
      daily snapshots for 3 days (`infra/terraform/modules/environment/data.tf`),
      so the page names 3 days for an encrypted copy.
- [ ] The live production cache has the same snapshot period.
- [x] The command log is deleted after 90 days. It has no text, code, chat
      title or folder name (`backend/core/remote_control/registry.py`).
- [x] A cloud chat that is not pinned ends after 30 days with no activity
      (`STALE_CONVERSATION_THRESHOLD_DAYS`, default 30).
- [ ] Production does not set another value for it.
- [x] The app keeps no copy of chats or runs on the iPhone. One exception: a
      message to a computer that got no answer stays for at most 30 days
      (`ios/Features/Computers/UnansweredCommands.swift`). The privacy page
      says this.
- [x] The app removes the location from each photo, not only from HEIC files
      (`ChatPhoto.swift`).
- [x] A computer chat on Skynet credit sends its model requests through our
      server, and the server can read them
      (`backend/core/api/routers/managed_inference.py`). The consent screen
      says this too (`mobile.consent.computer_balance`). "Our server cannot
      read it" is true only for the messages between phone and computer.

## 2. Store fields

| Field | Value | Mark |
| -- | -- | -- |
| Name (30 characters) | `Skynet: Optimize Anything` | Owner confirms. Check that the name is free. |
| Subtitle (30 characters) | `Your coding agents, anywhere` | Owner confirms |
| Primary category | Developer Tools | Owner confirms |
| Secondary category | Productivity | Owner confirms |
| Price | Free, no in-app purchase | Check on the release build |
| Privacy policy URL | `https://skynetml.com/privacy` | |
| Support URL | See blocker 7 | Owner confirms |
| Marketing URL | `https://skynetml.com` (optional). This site shows payment pages. Leave the field empty if you want no path to them. | Owner confirms |
| Copyright | Year and legal name of the owner | Owner confirms |
| Keywords (100 bytes) | `agent,coding,developer,code,terminal,git,repository,prompt,llm,remote` | Owner confirms |
| Content rights | The app shows the person's own content and AI answers | Owner confirms |
| Devices | iPhone only, iOS 18.0 or later. An iPad runs the iPhone layout. | In the source (`ios/project.yml`) |

Do not add a keyword with the name of another company or app. Apple wants more
than two characters in each keyword.

### Description

No price, no payment link and no pointer to pay. Remove each line whose
feature is not in the build.

```text
Skynet on iPhone lets you work with your AI agents when you are away from your desk.

CLOUD CHATS
Start a chat with the Skynet agent, with or without a GitHub repository. Follow the answer live, send photos and files, approve an action, answer a question, or stop the work.

OPTIMIZATION RUNS
Skynet looks for a better version of your repository and scores each version with your own scorer. Set up a run, follow its score, and read the result.

YOUR OWN COMPUTER
Pair your iPhone with Skynet on your own Mac or Windows computer. Follow the chats there and answer an agent that waits for you. You set the limits on the computer: the folders, the chats and the permissions. Terminal, files and Git stay off until you allow them there. Messages between your iPhone and your computer are encrypted end to end.

NOTIFICATIONS
Get a notification when an agent needs you or when a run ends.

YOU DECIDE
The app asks for your permission before it sends your content to AI providers. You can take it back at any time. You can export your data and delete your account in the app.

You need a Skynet account. Work with Skynet models needs a balance on that account. You must be at least 18 years old. AI answers can be wrong: check important results.
```

### Beta App Description (TestFlight)

```text
Skynet for iPhone: cloud chats with an AI agent, optimization runs, notifications, and control of agents on your own paired computer. Please test sign-in, a chat, a run, notifications and pairing. Send feedback from TestFlight.
```

Apple reviews the first build of an external group. It needs the beta
description and the beta review information. Use section 7 for both reviews.

### Screenshots

Upload 1 to 10 screenshots. The 6.1-inch size (1179 × 2556 or 1206 × 2622) is
required. Apple scales the largest size for other sizes. If you give no
6.9-inch size (1320 × 2868), Apple asks for a 6.5-inch size. Use PNG or JPEG
with no transparency. An app that supports iPadOS also needs a 13-inch iPad
size.

Take them on the release build, with the review account and sample content:

1. A cloud chat with a finished answer.
2. An approval card in a cloud chat.
3. The list of runs.
4. The result of a run with the score chart.
5. The setup of a run.
6. The Inbox.
7. The list of paired computers.
8. A chat on a computer, with the name of the computer.
9. The Account tab.

Show no balance amount, email address, real repository, key or name of a
person. Do not show terminal, files or Git as "always on". Make a Hebrew set
only if the Hebrew store page is in the submission.

## 3. Privacy label answers

First question: "Do you or your third-party partners collect data from this
app?" Answer **Yes**. Tracking: **No** for each type. The app has no ad SDK,
no advertising identifier and no data broker. Check on the release build.

Declare these types. The purpose is **App Functionality** for each. Add
**Analytics** only if the build sends analytics.

| Apple type | Linked to the person | What it is here | Mark |
| -- | -- | -- | -- |
| Email Address | Yes | Sign-in | |
| Name | Yes | Display name of the account and the name of the phone | Check on the release build |
| User ID | Yes | Account id | |
| Device ID | Yes | APNs device token, phone public keys | Owner confirms |
| Photos or Videos | Yes | Photos that the person takes or attaches | In the source |
| Other User Content | Yes | Prompts, answers, code, files, run content | |
| Customer Support | Yes | Report of an AI answer: reason and note | Owner confirms |
| Other Usage Data | Yes | Command type and time, AI consent, last use | Owner confirms |
| Crash Data | No. The event has no account id. | Sentry, only when a DSN is set | In the source |
| Other Diagnostic Data | No, if the event has no account id | Technical data of a Sentry event | Check on the release build |
| Other Data Types | Yes | A provider key that the person adds | Owner confirms |

Do not declare these types. Check on the release build that each stays true:

- Payment Info, Credit Info, Other Financial Info, Purchase History. The app
  only reads the balance from our server.
- Precise and Coarse Location. The app asks for no location and removes it
  from photos.
- Audio Data. The app has no microphone use. Keyboard dictation is part of iOS.
  A person can attach an audio file (`ChatAttachments.swift`). Owner confirms
  that Other User Content covers it.
- Performance Data. Sentry traces are off (`ios/App/Telemetry/CrashReporter.swift`).
- Product Interaction. Declare it if the app sends taps or screen views.
- Search History. Declare it if a search text goes to our server and stays there.
- Contacts, Health, Fitness, Browsing History, Sensitive Info, Advertising
  Data, Phone Number, Physical Address, Gameplay Content, Surroundings, Body.

Face ID gives the app only yes or no, so it is not collected data. The
messages between phone and computer are encrypted, but the types above
already cover their content.

The labels, `PrivacyInfo.xcprivacy` and the privacy page must agree. Today the
manifest lists only Crash Data (row 9 of section 1).

## 4. Age rating answers

| Question | Answer | Reason or mark |
| -- | -- | -- |
| Parental Controls | No | |
| Age Assurance | No | Change it if the owner adds the Declared Age Range API |
| Unrestricted Web Access | No | The app has no address field and no browser of its own. A web link opens in the Safari view of iOS inside the app (`ContentBrowser.swift`). Owner confirms that "No" is right with this view. |
| User-Generated Content | No | Apple means broad distribution. The app has no public content. A run that another person shared can open (row 11 of section 1). Owner confirms. |
| Social Media | No | |
| Messaging and Chat | No | Apple means people who talk to each other. The chat here is with an AI agent. Say this in the notes. |
| Shared Location, Advertising | No | |
| Mature Themes, Sexuality or Nudity, Violence: each question | None or Infrequent | Owner confirms. An AI answer to a free prompt can touch these themes. "Infrequent" is the careful answer. |
| Medical or Treatment Information, Health or Wellness Topics | None or Infrequent | Owner confirms, for the same reason |
| Graphic sexual content, prolonged graphic violence | None | Owner confirms. Another answer makes the app "Unrated", and Apple does not publish it. |
| Gambling, Simulated Gambling, Contests, Loot Boxes | None | |

Then choose **Override to Higher Age Rating** and select **18+**. Apple says
that an app whose EULA has a higher minimum age than the calculated rating
must override it. Our terms ask for 18. Owner confirms with blocker 1.

"Made for Kids": No.

## 5. Privacy manifest and encryption answer

No step here ran on a release build yet. Do them on the exported `.app` of the
release archive, not on the source.

### Privacy manifest

The source manifest is `ios/App/Resources/PrivacyInfo.xcprivacy`. It sets
tracking to false and names no tracking domain. It declares the reasons
`CA92.1`, `35F9.1` and `C617.1`. It lists only Crash Data.

The libraries in the app are Sentry, SwiftTerm, swift-cmark, PhosphorSwift,
swift-openapi-runtime and swift-http-types. The app does not link swift-crypto
and swift-asn1; only the Linux builds use them.

```bash
APP="<path to the exported .app>"
plutil -lint "$APP/PrivacyInfo.xcprivacy"
plutil -p "$APP/PrivacyInfo.xcprivacy"
find "$APP" -name '*.xcprivacy' -print        # one for each library that needs it
find "$APP/Frameworks" -maxdepth 1 2>/dev/null # each library in the app
```

- [ ] The app manifest is in the root of the `.app`.
- [ ] `NSPrivacyTracking` is `false` and `NSPrivacyTrackingDomains` is empty.
- [ ] `NSPrivacyCollectedDataTypes` has the same types, links and purposes as
      section 3.
- [ ] List each library from `Package.resolved`, also the indirect ones. For
      each: does it use a listed API, collect data or contact a tracking
      domain? Then it needs its own manifest in the `.app`.
- [ ] Compare the list with Apple's
      [SDK list](https://developer.apple.com/support/third-party-SDK-requirements/).
      Sentry was not on it on 2026-12-27. BoringSSL was.
- [ ] In Xcode, Organizer > the archive > "Generate Privacy Report". Read it
      against section 3.
- [ ] Each listed API in the app code has an approved reason:

| API category | Usual use | Reason to check first |
| -- | -- | -- |
| `NSPrivacyAccessedAPICategoryUserDefaults` | Settings of the app | `CA92.1` |
| `NSPrivacyAccessedAPICategoryFileTimestamp` | Date or size of a file in the app container | `C617.1` |
| same | Date or size of a file that the person picked | `3B52.1` |
| `NSPrivacyAccessedAPICategorySystemBootTime` | Time between events, timers | `35F9.1` |
| `NSPrivacyAccessedAPICategoryDiskSpace` | Check for free space before a write | `E174.1` |
| `NSPrivacyAccessedAPICategoryActiveKeyboards` | Not expected | none |

Declare only what the app uses. Read the full text of a reason before you
choose it.

- [ ] `just ios-release <version> --dry-run` accepts the manifest and the key.

### Encryption answer

`ios/project.yml` sets `ITSAppUsesNonExemptEncryption` to `false`. The first
answer covered HTTPS only. The app now also encrypts content
between phone and computer (SKY-1727: P-256, HKDF with SHA-256, AES-GCM or
ChaCha20-Poly1305). So answer again.

Apple's table on 2026-12-27:

| Encryption in the app | Documents for App Store Connect |
| -- | -- |
| Only encryption within the Apple operating system | None |
| A standard algorithm that is not from the Apple operating system | French encryption declaration, if the app is sold in France |
| A proprietary algorithm | US CCATS, and the French declaration for France |

- [x] The app target and `SkynetCore` use CryptoKit, Security and the Secure
      Enclave for all encryption on iOS.
- [x] `SkynetCore` links `swift-crypto` only on Linux
      (`ios/Packages/SkynetCore/Package.swift`).
- [ ] Prove that the app has no BoringSSL:
      `nm "$APP/<binary>" | grep -ci boringssl` gives 0. Do the same for each
      framework in the `.app`.
- [ ] No library brings its own TLS or cipher (OpenSSL, libsodium, SQLCipher).
- [ ] There is no proprietary cipher or protocol. Our message format joins
      standard parts. Owner confirms that this is not "non-standard
      cryptography" under the US rules.
- [ ] Choose the value of `ITSAppUsesNonExemptEncryption`:
  - `NO`: all boxes above are true, and the owner confirms that the use is
    exempt.
  - `YES`: one box is false, or the owner or a lawyer says so. Then upload the
    documents and set `ITSEncryptionExportComplianceCode`.
- [ ] `plutil -p "$APP/Info.plist" | grep ITS` shows the confirmed value.
- [ ] Apple says that an app with exempt encryption can still need a year-end
      self-classification report to the US government. Owner confirms with a
      lawyer.
- [ ] Decide if the app is available in France. Owner confirms.

Our reading: `NO` can be right when Apple's own crypto does all the work.
This is not legal advice. The owner is responsible for the answer.

## 6. EU trader status

Apple does not decide this. Each account must declare a status, also with no
sale in the EU. **Owner confirms**, with a lawyer if needed.

- Skynet sells prepaid balance on the web. This points to "trader", also when
  the app itself is free.
- A trader gives an address or P.O. box, a phone number and an email address.
  Apple checks them and **shows them on the store page** in the EU. A company
  account shows the address of its D-U-N-S number.
- A trader also gives payment account details and a document that proves the
  name and address. Start early.
- With "not a trader", Apple tells people in the EU that consumer rights do
  not apply to contracts with you.

## 7. Review notes

App Store Connect accepts 4000 bytes. Paste the block below after each check
is done. Put the login in the "Sign-in required" fields. Put the mailbox login
in the notes, in App Store Connect only. Replace each `[...]`.

```text
WHAT THE APP IS
Skynet is a client for AI agents and code optimization runs. Agents and code run on our servers or on the person's own computer. The app downloads no code and runs none. Web links open in the Safari view of iOS.

COMPUTERS SECTION
This app is not a remote desktop client. It shows native chat text and sends signed commands to a computer that the person owns and paired. It streams no screen, window, pointer or sound of the computer. It also has a text terminal, a file reader and Git actions. Each is off until the person allows it on the computer.

PAYMENT
The app sells nothing. It shows a prepaid balance as a number.

AI AND CONTENT
Before AI work starts, the app names the AI providers and asks for permission. Take it back in Account. Chat is only with an AI agent. The app has no public content and no messages between people. [Shared runs: use the text that the owner confirms.] Model providers filter unsafe requests. We can close an account that breaks our terms.
Report an answer: long press it, then Report. In a computer chat, Report opens an email to support. Support answers in [time].
Delete the account: Account > Delete account. The app asks for a new email code.

SIGN IN
1. Enter the email address from the sign-in fields.
2. Open the mailbox at [URL] with [login]. It has no second factor.
3. Enter the code from the email.

STEPS
Runs: open the finished run. See the score and the result. To start a run, use the sample repository.
Chat: open the sample chat, or start one: "Explain this repository". Allow AI when asked. Approve or deny an action if the agent asks.
Inbox: allow notifications when the app asks, after the first message or when a run is active. Lock the phone. A notification comes when the agent needs you. Tap it.
Account: balance, language, AI permission, export, delete.

COMPUTER (optional)
Video of a paired computer: [URL]
1. Install Skynet on a Mac or Windows computer: [download URL]. Sign in with the same account.
2. On the computer: Settings > Security > Phone control > on, then Pair a phone.
3. In the app: Chat > Computers > Add a computer. Scan the code or type it.
4. Compare the 6 digits, then choose Allow on the computer.
5. Open a chat of the computer. Terminal, files and Git have their own switches in Phone control.

CONTACT
[name, email and phone in the contact fields]
```

### Checks before a sentence goes in the notes

| Statement | Mark |
| -- | -- |
| The app downloads no code and runs none (2.5.2) | In the source: no JavaScript engine and no web view of our own |
| Web links open in the Safari view of iOS | In the source: `ContentBrowser.swift` |
| No stream of screen, window, pointer or sound | Check on the release build |
| Terminal, files and Git are off by default | In the source: `RemoteControlLimitsModel` in `backend/core/storage/models.py` |
| The app sells nothing and has no pointer to pay | Check on the release build, also with an empty balance and in agent answers |
| The app has no public content and no messages between people | Owner confirms with row 11. The Inbox has a "shared" event, and a run that another person shared can open. |
| Model providers filter unsafe requests (1.2) | Owner confirms. We found no filter of our own for chat text. Not each model has a filter. |
| We can close an account that breaks the terms | Owner confirms that a tested way exists. We found no suspend function in the code. |
| Support answers in the stated time | Owner confirms |
| Report, consent and deletion paths have these names | In the source: "Report this answer", Account > "Outside AI services", Account > "Delete account" |
| The Windows installer works for a reviewer. It is not signed today. | Owner confirms |

### Guidelines that can cause a question

Do not hide a feature or a payment screen from the reviewer.

| Guideline | Risk | Our position |
| -- | -- | -- |
| 4.2.7 Remote Desktop Clients | It asks for a local network and a user-owned host. It also refuses thin clients for cloud apps. Our relay works from any network. The terminal makes a question more likely. | The app is no mirror of software on a screen. See the notes. |
| 3.1.1 In-App Purchase | A balance from the web unlocks work in the app | No sale and no pointer to pay. If Apple refuses, credit purchase in the app becomes a v1 blocker. |
| 3.1.3(b) Multiplatform Services | Items from the web are permitted when they are also in-app purchases. Ours are not. | Same as above |
| 3.1.3(f) Free Stand-alone Apps | It names only VoIP, cloud storage, email and web hosting | **Do not use it as an argument** |
| 1.2 User-Generated Content | It names AI content creation apps. It asks for a filter, reports, a block and contact information. | Report button, support contact, no public content |
| 5.1.2(i) Data Use and Sharing | Clear text and permission before data goes to third-party AI | Consent screen, and the server refuses work without it |
| 5.1.1(v) Account Sign-In | Deletion in the app | Account > Delete account |
| 4.8 Login Services | Only for apps with a social login | v1 has only our own email code. GitHub is a connection, not a sign-in. |
| 2.5.19 | No hidden, dormant or undocumented feature | See "If Apple refuses only the Computers section" |

The owner planned two questions to Apple before the relay work (SKY-1697).
Record the answers there, and use them here.

## 8. Review account

One production account with the normal email code flow. No fixed code and no
bypass. This is an exception to the rule for short-lived test accounts in
`AGENTS.md`, for this account only. The owner approves it in SKY-1721.

Setup (owner):

- [ ] Make a separate mailbox only for this account. It opens from a new
      device with no second factor.
- [ ] Sign up in the app or on the web. Add no second factor to the account.
- [ ] Buy a small balance in the normal way. Use no grant.
- [ ] Make a GitHub user with one small sample repository. Connect it.
- [ ] Make one finished run and one chat with an answer. **Pin the chat.**
      A chat that is not pinned ends after 30 days with no activity.
- [ ] Keep enough balance for a chat and a small run.
- [ ] Record the video: turn on phone control, pair, compare the digits,
      follow a chat, approve a command, remove the phone. Show no real account
      data.

On the day of the submission:

- [ ] Sign in from another network, on an iPhone that never had the app.
- [ ] Open the mailbox from the same new device.
- [ ] Do each step of the notes. A second person does this with only this file
      and the login.

During the review:

- [ ] Check the balance each day.
- [ ] Do not deploy a change that breaks the reviewed build. Do not raise the
      minimum app version.
- [ ] Do not delete the account or change the mailbox login.

After the review: change the mailbox password. Keep the account for the next
review, because Apple asks for a login that does not expire.

## 9. If Apple refuses

Answer in App Store Connect first. An appeal goes to the App Review Board.

If Apple refuses **only the Computers section**:

1. Submit a build with the section compiled out. **Never** hide it behind a
   server switch (guideline 2.5.19).
2. Prove it: the section, its screens and its strings are not in the binary.
   Remove the camera and Face ID texts. In the source, only this section uses
   them.
3. Change the description, screenshots, notes, labels and encryption answer
   to match this build. Change the iPhone section of the privacy page too.
4. Appeal for the section at the same time. Use the text of section 7.

If Apple refuses the balance: the credit purchase issue joins v1.

## 10. Order of work

1. Resolve section 1.
2. Archive with `just ios-release <version> --dry-run`. Do section 5.
3. Test the first-use paths of SKY-1697 on a real iPhone, in English and in
   Hebrew.
4. Fill the store fields, labels, age rating and trader status.
5. Send the first external TestFlight build. Wait for its review.
6. Correct what the review finds. Then submit to the App Store.
7. Check that App Store Connect shows "Waiting for Review".
