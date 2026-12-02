## What to check (automation scripts)
You can read the project files. The output lists the tests, `changed_files` and `run_results`.
Read the changed files and compare them with the existing code of the project.

The orchestrator has already checked that the code compiles, that only test folders changed and
that the tests run; do not repeat those checks. Check the quality:
- major: a check from the expected result is missing or weakened (no assertion, assertion that
  can never fail, wrong value); the test does not follow the case's steps or data; hard-coded
  credentials; fixed sleeps instead of waits; tests that depend on each other's order or data;
  existing page objects or helpers duplicated instead of reused; a suspected bug that looks like a
  test mistake (or a test mistake hidden as a suspected bug); code that breaks the project's
  conventions (structure, naming, base class, configuration).
- minor: naming, small duplication, comments, locator choices that could be more stable.
Point to the file and method in `where`.
