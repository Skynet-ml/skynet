# Run setup contract

The browser and the server both turn a wizard setup into the body of
`POST /blackbox/run`. These files test that both give the same body.

- `cases.json`: setups and the request that each one gives. `base` is a whole
  wizard state. Each case merges its `state` parts over the same parts of
  `base`. The other keys are what the browser adds: the payments, the saved
  secrets, the repository's own files, the sandbox providers and the limit.
- `agent-patch.json`: patches of the setup agent and the setup that each one
  gives. `keys` lists each key that the open page applies. `notSavedByServer`
  lists the keys that need the page. `refusedInPhoneChat` lists the keys that
  the page applies outside that handler, from a tool that a phone chat cannot
  use.
- `draft-fields.json`: each field that a draft can hold.

Readers:

- TypeScript: `frontend/src/features/submit/lib/repo-run.contract.test.ts` and
  `frontend/src/features/submit/hooks/agent-patch.contract.test.ts`
- Python: `backend/core/api/tests/test_setup_draft_submit.py` and
  `backend/core/api/tests/test_phone_setup.py`

## The draft of a phone chat

The agent's tools return a `wizard_state` patch. In a web or Mac chat, the open
page applies the patch and saves the draft. In a phone chat, the server applies
it to the stored draft (`backend/core/api/phone_turn.py`) before the agent reads
the tool result. The agent and the app get the same `setup_draft`:

- `revision`: the draft's revision, or 0 when the server could not read it.
- `fields`: the saved fields.
- `skipped`: each setup field that the server did not save. Absent when it saved
  all of them.
- `reason`: only when the server saved no field, for one of these reasons.
  - `locked`: an open page or a web or Mac turn holds the edit lease. That page
    keeps its own setup.
  - `submitting`: a submit starts the run now.
  - `deleted`: the setup became a run during this turn, or a person discarded it.
  - `refused`: the server refused the save. `code` has the error code.
  - `failed`: the save failed.
- `note`: English text for the agent, with `skipped`. An app does not show it.

A result with no setup field has no `setup_draft`. A phone turn never takes the
lease from a page. While such a page has the lease, `start_optimization` answers
`wizard.setup_draft.locked` (409) in place of a new or cloned setup.

- A phone can also save the patch itself. A save from an old revision changes
  nothing and returns the current draft.
- The edit lease id (`writer`) of a phone must not start with `page-`. That
  prefix is for the pages of the web app and the Mac app. A phone that sends it
  gets `auth.phone_route_not_allowed` (403).
- A phone reads the draft without keys, endpoints and typed secret values. Its
  save does not remove them (`backend/core/api/phone_setup.py`).
- On a draft with a folder of the person's computer (`localPath`), a phone and
  its agent change no code, file list, editable path or setup command. The
  agent's keys go into `skipped`.

A new wizard field fails the TypeScript test until `draft-fields.json` has it.
Then the Python test fails until `backend/core/api/setup_draft_request.py`
supports or refuses the field.

## Patches of the setup agent

A tool of the setup agent gives a `wizard_state` patch. The server stores
nothing: the page or the phone that shows the chat puts the patch into the
setup draft. `patch-cases.json` tests that both give the same setup.

- `new_session`: the setup that a first write starts from.
- `sessions`: stored setups, each as changes of `new_session`.
- `cases`: a stored setup (`null` for a chat with no setup), the results of one
  turn in their order, and the `changes` that they make. All other parts of the
  setup stay. When a phone may not write a part, `phone` has the changes of the
  phone and the names of the parts that it leaves out.
- `fields`: each name that a patch can hold. `applied` has a case for each name.
  `left_out` says why a phone does not write a name. `not_stored` says why no
  setup holds a name. `request_names` and `web_names` join two names of one field.

- `agent_state`: the `wizard_state` that the next turn sends for each stored
  setup, so that the agent knows what is set. `browser_only` says why the phone
  does not send a field of the browser. A new field of the web form fails the
  TypeScript test until it is here, and then the Swift test. The web form sends
  no model and no limit after a reload, so the phone does not send them either.

Readers:

- TypeScript: `frontend/src/features/submit/lib/draft-patch.contract.test.ts`.
  It runs the web app's own path from the patch to the saved draft.
- Swift: `RunSetupPatchTests.swift` in `ios/Packages/SkynetCore`

A new field of `WizardUpdateRequest`, or a new field that the web form writes,
fails the TypeScript test until `fields` and a case have it. Then the Swift test
fails until the phone writes the field or names it.

The web app sets the mark `createdBySkynet` in its Task screen and not on this
path, so the case for `repo_created_by_skynet` does not show the mark.

The phone differs from the web app in two points. It reads a patch only from
`wizard_state`, while the web app also takes a result with no such part. It
leaves out a model config with an endpoint, a key or an `extra` value other than
`reasoning_effort`; the server refuses such a config of a phone's own turn.
