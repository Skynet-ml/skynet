# Run setup contract

The browser and the server both turn a wizard setup into the body of
`POST /blackbox/run`. These files test that both give the same body.

- `cases.json`: setups and the request that each one gives. `base` is a whole
  wizard state. Each case merges its `state` parts over the same parts of
  `base`. The other keys are what the browser adds: the payments, the saved
  secrets, the repository's own files, the sandbox providers and the limit.
- `draft-fields.json`: each field that a draft can hold.

Readers:

- TypeScript: `frontend/src/features/submit/lib/repo-run.contract.test.ts`
- Python: `backend/core/api/tests/test_setup_draft_submit.py`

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
