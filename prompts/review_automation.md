## What to check (automation scenarios)
- Every test case has exactly one decision, and the automate / keep manual decision is sensible:
  stable, repeatable, machine-checkable cases are automated; cases needing human judgement,
  unclear rules ("To confirm with BA") or uncontrollable third parties stay manual.
- The layer is the lowest one that still proves the expected result (API before UI when possible).
- Each scenario has Given, When and Then; steps describe behaviour, not clicks or locators.
- Every check of the manual case's expected result appears as a Then / And step; nothing is invented.
- Examples tables match the placeholders used in the steps. No credentials.
