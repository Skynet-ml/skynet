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
it to the stored draft (`backend/core/api/phone_turn.py`). The tool result then
has `setup_draft` with the new `revision` and the saved `fields`. `skipped` names
each setup field that the server did not save. The result has
no `setup_draft` when an open page or a web or Mac turn holds the edit lease,
because that page keeps its own setup. A phone turn never takes the lease from
such a page. Its `start_optimization` then answers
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
