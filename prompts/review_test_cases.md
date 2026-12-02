## What to check (test cases)
- Every scenario of every requirement is covered by a case.
- Every case has summary, module, system, preconditions, steps, test data, expected result, type, priority.
- Each step is one concrete action; the expected result is specific and checkable, with UI/API/DB
  checks where the flow produces them.
- Expected results agree with the acceptance criteria; unclear rules say "To confirm with BA".
- No credentials, no duplicate cases; type and priority match the scenario.
- API cases (with `api`): the endpoint and method exist in the story or the API endpoints list (an
  invented endpoint is major); the expected status code fits the case (validation errors are not
  200; no login is 401, wrong role 403, unknown id 404); response checks are concrete (field names
  and values, not "response is correct"). For an endpoint in scope, missing negative coverage
  (required field, invalid value, limits, 401 / 403) is major when the story or the definition
  makes it relevant.
