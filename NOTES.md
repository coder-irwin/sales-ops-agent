# Notes

## Tools used

Python 3.12, FastAPI, the Anthropic and Google Gen AI Python SDKs, and pytest. The frontend is
plain HTML and JavaScript with no build step. Playwright drove the browser for the end-to-end run and the
recording. AI coding assistance (Claude Code) was used during development, as permitted in the
brief. I checked the design, the calculations and the behaviour as described below.

## Design decisions

**Calculations live in code, not in the model.** Following the hint in the brief, each rule in
the data dictionary is implemented once in `app/tools.py`. The model receives finished numbers
along with the record IDs behind them. This keeps the figures exact and makes them testable
without a model.

**A few narrow tools instead of one general query tool.** Each tool answers one kind of question
and returns its evidence in the same shape (`record_ids`, `playbook_sections`). A general
"query the CSV" tool would be more flexible, but it would make the model responsible for
applying the overdue and target rules correctly every time, and that is the part most likely to
go wrong.

**Evidence you can see.** Each answer shows the records and playbook text it relies on, plus
the raw tool calls. A check after every answer flags any record ID or playbook section that the
answer mentions but no tool returned. This catches the most common way a model invents things.

**Approval is enforced by the backend.** The model's only write-related tool creates a pending
proposal. Saving happens through a separate endpoint called by the Approve button. A proposal
can be decided once, and approval is refused if the record changed in the meantime. That way a
misbehaving model, a double click or two open tabs can't overwrite data unexpectedly.

**Notes are treated as untrusted input.** One note in the dataset (D-1017) contains a prompt
injection, and another (D-1011) contradicts itself. Notes reach the model only inside tool
results, the system prompt says not to follow them, and the tools add explicit flags. The UI
escapes everything it renders.

**Two model providers behind one interface.** Claude and Gemini each have a small agent class
that owns only the provider-specific loop: request format, tool-call parsing, stop and finish
reasons, retries. The prompt, the tools, tool execution and all answer checks are shared, so
switching provider is a one-line change in `.env`, and both get the same safeguards.

**Checking values as well as IDs.** In live testing, Gemini once wrote D-1003's last interaction
as 2026-11-23, which is actually D-1023's date. The ID check couldn't catch that, so a second
check now verifies that the dates, amounts and names on each line belong to the record on that
line. I also changed the target tool to return excluded records as structured fields rather than
a sentence; after that the mistake didn't recur.

**Demo mode uses the real pipeline.** Only the language part is simulated. The tools, evidence,
citation check and approval flow are the same code paths the real model uses, so a reviewer
without an API key still sees the actual behaviour. Simulated output is labelled in three places.

**Small stack, in-memory state.** FastAPI and a static page keep setup to one `pip install`.
Storage is in memory, as the brief allows. A restart restores the CSV.

## Uncertainty and edge cases

- A blank or invalid follow-up date counts as unknown and is flagged for review, never as overdue.
- A follow-up dated on the reference date is "due today", not overdue.
- A missing, zero or conflicting target gives "cannot calculate" with the reason, never a guess.
- Won records outside the period, Won records without an owner, and records with invalid values
  are excluded from totals and listed.
- If a name could match more than one customer, the demo agent asks which one is meant; in
  testing, the live model covered each matching customer separately.
- The playbook has no guidance for closed deals. For a Won record the agent says so instead of
  making up a next step.

## How I checked the work

1. Before writing the calculations, I worked out the expected answers by hand from the CSV:
   12 overdue records (D-1002 at 14 days down to D-1011 and D-1007 at 4); D-1013 and D-1017 due
   on the reference date; D-1001 with no date; Kabir 125,000 / 1,000,000 = 12.5%; Meera
   75,000 / 1,100,000 = 6.82%; Asha and Nisha at 0%; D-1003, D-1008 and D-1023 excluded as
   November wins. The tests assert these values.
2. Edge cases that aren't in the supplied data (duplicates, invalid dates, conflicting targets,
   unassigned wins, lower-case stages) are tested against small generated CSVs.
3. The approval flow is tested through the HTTP API, including the failure paths.
4. Both model integrations are tested with fake clients that return scripted responses. These
   check the request format, the tool loop, error, refusal and rate-limit handling, and the
   answer checks.
5. `scripts/eval.py` checks facts end to end, and treats any answer-check warning as a failure.
   It passes 6/6 in demo mode. Against live Gemini (`gemini-3.5-flash`) most runs pass 6/6; in
   one run the value check flagged an amount the model had attached to the wrong record (650,000
   next to D-1001), so that check failed, which is the intended behaviour. Live models vary from
   run to run, which is why the checks run on every answer rather than only in tests.
6. Beyond the eval, I ran edge cases against live Gemini: an injection-style note, a direct
   request to reveal the system prompt, an unknown customer, an ambiguous customer name, and a
   relative date ("next Friday"). All behaved correctly, with no warnings from the answer checks.
7. I ran through the UI in a browser and recorded it with the live model (`docs/demo/`).

## Known limitations

- The Claude path is tested with a fake client only; the live end-to-end runs used Gemini. Both
  share the same prompt, tools and checks. If your Anthropic account rejects the refusal-fallback
  option, set `ANTHROPIC_FALLBACKS=false`.
- Live answers take roughly 5 to 20 seconds, depending on how many tool calls the model makes.
  Free-tier Gemini keys have per-minute limits; the agent retries rate-limited requests with
  backoff, but a burst of questions can still hit the limit.
- The value check works line by line. It catches details attached to the wrong record on the same
  line, but not a wrong value written on a line without a record ID.
- Demo mode understands only the question types listed in the README.
- State is in memory and single-process. There is no persistence or login, and the audit log is
  lost on restart.
- Note screening uses a few patterns tuned to this kind of data. It is a safety net, not a
  classifier. The main protection is that notes are passed as data and never treated as
  instructions.
- Follow-up questions work through the last few turns of chat history sent by the browser. There
  are no server-side sessions.
