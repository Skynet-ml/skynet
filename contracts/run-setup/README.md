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
