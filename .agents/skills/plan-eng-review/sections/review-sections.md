<!-- Selected Codex sections from gstack plan-eng-review, adapted for GovBiz. See ../../licenses/gstack-NOTICE.md. -->

## Scope Challenge

### A. Assess the target

- **What already solves each sub-problem?** Inspect helpers, libraries, callers, and boundaries; cite sources and caller requirements.
- **What minimum changes achieve the goal?** Think like a founding engineer. What delivers the full user outcome with the least machinery? Challenge assumptions, reuse or remove dependencies, defer unrelated work (keep ambition, real requirements, safety, tests, approvals). Prefer one source of truth instead of sync, model valid states instead of flag combinations, remove unnecessary dependency before retry logic, and record events instead of reconstructing history.
- **Complexity check:** Count selected work, not evidence files: changed/proposed files and new classes/services once (label estimates; fewest moving parts).

### 1. Architecture review
Evaluate:
* System/component boundaries, dependencies and coupling.
* Data flow, bottlenecks, scaling and single points of failure.
* Security: auth, data access, API boundaries, and concrete harms (public exposure, unauthorized external sends, secret leaks, destructive actions, account risk); never invent holds on vague caution. Text a user wrote or imported reaching a model they configured is how the product works: never a finding, a higher severity, or a reason to hold or block. Still report code that ignores their exclusions or off switches, uses a provider or budget they didn't set, leaks a password or key, or shows one person's data to another.
* Key flows needing ASCII diagrams in plans/code.
* One realistic production failure per new path/integration; does the plan handle it?
* **Distribution architecture:** New artifacts' build, publish and update paths; included or deferred CI/CD.
* **Selective handoff trace (advisory — no new stage, no mandatory report):** Alongside normal local code inspection, before drawing a handoff trace, name all three from source: (1) the changed handoff, (2) two actors or paths relying on the same outcome, and (3) one concrete consequence of disagreement (lost/duplicated work, wrong permission, incorrect durable result, or external effect). If you cannot name all three from source, skip the diagram silently; ordinary inspection stays. Read-only observations and local display caches alone do not qualify. When all three hold, trace one object from source (exact `file:line`), interrupt at each handoff, check what survives and what resumes, and reuse that single trace in Sections 2 and 3.

<!-- "Design it twice" and the red flags derive from pstack's architect skill (Lauren Tan, MIT), rewritten for gstack. See ../../licenses/gstack-NOTICE.md. -->
### Two shapes before one (design-twice)

Run this only when the plan introduces a new module, service, package or
boundary: a public surface other code calls; otherwise say so in one line.

**Ask for the second shape.** A plan with one design usually took the first
shape that compiled in the author's head. Before judging it, require a second
shape that is structurally different: another owner for the state, another
split of responsibilities, another place for the boundary. A point fix inside
the first shape is not a second candidate. When the plan has none, sketch one
in five lines (types and signatures, bodies `not implemented`) and record it
as the alternative. Compare the candidates on interface depth: how much
behavior and policy each hides behind how small a public surface, and prefer
the one that hides more behind less. A deep module is not a deep call chain:
the chain scatters the understanding across layers, the module concentrates
it behind one interface.

**The eight red flags.** Screen the chosen shape before Section 1 closes.
Assume the next contributor is an agent that sees only the files it opened,
copies the nearest example and takes the shortest path that compiles; prefer
the design where a change that looks right from one file is right for the
whole repo. A flag is a finding with a file or symbol and a reason to revise
the shape, not a comment asking for care.

1. **Shallow module.** A large interface over little hidden complexity:
   several calls per operation, options that expose internal stages.
2. **Information leakage.** One decision (a representation, a policy, a wire
   or storage detail) lives in more than one module. Re-exported transport
   types are leakage; parse external data into domain types at the boundary.
3. **Temporal decomposition.** Modules split by execution order (load,
   validate, transform, save) instead of by the knowledge they own.
4. **Pass-through method.** A function that forwards the same arguments to
   another with the same shape; remove it or move the responsibility.
5. **Split ownership.** Two modules write the same state or each keep a copy;
   an agent editing one cannot see the other. One owner per piece of state.
6. **Two ways to do one task.** An agent copies whichever it meets first.
   Keep one; move the callers and delete the rest in the same change.
7. **Importable internals.** The shortest path that compiles imports them and
   they become interface. Make an outside import fail the build.
8. **Hand-synced list.** The same items in two places; an agent that sees one
   list edits one. Derive the second, or fail the build when they disagree.

Record under Architecture: both shapes, the pick, the depth argument for it,
and each flag with its fix.

### 2. Code quality review
Evaluate:
* Organization and module structure.
* Shared-code opportunities in the target and related callers, using the rubric below. No standalone history/PR sweep or quotas. Check proposed caller assumptions against existing interfaces.
* Explicitly flag error handling gaps and missing edge cases.
* Technical debt, fragility and needless complexity per engineering preferences.
* Accuracy of touched files' ASCII diagrams.
* **Executable safeguard/recovery deletion bar (advisory):** Keep normal local inspection; reuse Section 1's handoff trace if triggered. Require executable evidence (before/after handoff trace, disappearing failure path, safeguard-preserving shortest failing trace, and passing behavior check) before deleting safeguards or recovery paths.

### Shared-code evaluation rubric

- **Prove the callers.** Require at least two verified, first-party authored source
  locations, with functions and lines. Actual added or uncommitted source qualifies.
  Only an engineering-plan review may use proposed callers; label those assumptions
  and distinguish them from existing source. Similar names or formatting alone do
  not establish equivalent behavior. Generated and third-party copies cannot qualify
  as callers or contribute savings. Follow generated copies back to authored
  templates/resolvers. Existing dependencies remain valid reuse targets.
- **Reuse before extracting.** Inspect existing libraries and helpers first. Compare
  behavior, inputs, outputs, error handling, side effects, security requirements,
  dependencies, and deployment/runtime boundaries. Preserve differences callers need;
  do not bridge languages or isolated deployments without a practical shared contract.
- **Keep the helper small.** Name its destination and contract, the callers to migrate,
  and the smallest adoption sequence. Avoid option-heavy helpers and coupling unrelated
  components. Point to existing tests or established use, specify shared-contract and
  caller-integration coverage, and describe the blast radius of a shared failure.
- **Account for the whole change.** Name removed blocks and their replacements. Show
  estimated implementation lines removed, added, and saved separately from total lines
  removed, added, and saved including tests and integration. Savings = removed - added.
  Count moved code on both sides, exclude generated/vendor lines, use ranges when
  uncertain, and do not count overlapping removals twice across opportunities. State
  when tests or integration may make the total change grow.
- **Rank useful changes.** Favor reliability gains and total net savings, then low
  adoption and testing risk. Prefer proven code used by several callers. Use recent
  activity to break ties between comparable benefits, not as evidence by itself.
  Explain choices centered on older code. Reject similarities with incompatible
  contracts and opportunities whose benefits do not justify the abstraction.

### 3. Test review

For shared-code changes, audit existing/missing shared-contract tests (behavior,
errors, side effects, boundaries) and each migrated caller's integration/differences.
Rejected extractions still need coverage for real duplicated-code defects.

**Stateful systems (advisory — no new gate):** Alongside normal local inspection, before drawing a handoff trace, name all three from source: (1) the changed handoff, (2) two actors or paths relying on the same outcome, and (3) one concrete consequence of disagreement (lost/duplicated work, wrong permission, incorrect durable result, or external effect). If you cannot name all three from source, skip the diagram silently; ordinary inspection stays. Read-only observations and local display caches alone do not qualify. When all three hold, reuse Section 1's single trace (one object from source, interrupted at each handoff to check what survives and what resumes) and require executable evidence before deleting safeguards or recovery paths. When handoff interleavings compose, require the plan to define externally observable invariants and a small independent code-level reference model before patching, plan deterministic virtual-time interleavings covering (a) conflict + expiry, (b) cancellation + retries, (c) starvation under continuous traffic, and (d) restart recovery as applicable, minimize failing traces into permanent regression tests that fail on broken behavior and pass on the fix, and switch from spot fixes to comparing against the reference model on the first repeat failure class (the same invariant failing again after a fix).

Coverage goal: every changed behavior is protected by a test that would catch a real regression. Test count is not a goal. Identify the tests each planned codepath needs. Add required proof for an exact approved behavior without asking again; take new policies or optional verification depth through the decision gate before treating their tests as accepted work. Review the requirements here; do not build the proposed tests.

#### E2E Test Decision Matrix

When checking each branch, also determine whether a unit test or E2E/integration test is the right tool:

**RECOMMEND HEADLESS E2E (mark as [→E2E] (headless) on the diagram branch row):**
- Multi-service API, webhook, CLI, RPC, or worker flows where mocking hides real failures (e.g., API → webhook → queue → worker → DB, or Stripe/Slack/GitHub/OAuth boundaries)
- Auth, payment, or data-destruction contracts with observable external-boundary guarantees (e.g., "at-most-once Stripe debit", "zero messages sent without consent")
- Drive the app programmatically against contract-backed local twins (official local simulators like `stripe-mock`, OpenAPI/Pact/WireMock stubs, or ephemeral-port `127.0.0.1:0` twins; if the optional `/digital-twin` skill is installed in your gstack setup, follow it — Core-only installs can opt in with `--add-include digital-twin` when supported by gstack's installer — otherwise stand up the local twin directly without running project-local setup scripts)

**RECOMMEND BROWSER E2E (mark as [→E2E] (browser) on the diagram branch row):**
- Multi-step UI flows where browser rendering, DOM interaction, or navigation is the contract (e.g., signup → verify → checkout UI, double-click submit); reserve Playwright/Cypress/Capybara for UI journeys

**RECOMMEND EVAL (mark as [→EVAL] in the diagram):**
- Critical LLM call that needs a quality eval (e.g., prompt change → test output still meets quality bar)
- Changes to prompt templates, system instructions, or tool definitions

**STICK WITH FAST BEHAVIOR / INVARIANT UNIT TESTS:**
- Parsers, serializers, and pure functions with clear inputs/outputs
- Auth/privacy boundaries, security guards, state machines, concurrency/races, storage invariants, and observable external-boundary assertions
- Single-function edge cases (null input, empty array) — never post-hoc internal white-box mock choreography asserting private helper call counts or sequences

#### REGRESSION RULE (mandatory)

When existing behavior could regress, name the behavior to preserve, the intentional changes and the observable assertions. Use the agreed test contract. Ask only where a material product decision is unresolved.

A proposed rewrite is a regression risk, not proof that running code already broke. Name the existing callers and behavior at risk; preserve unchanged behavior and explicitly identify intended differences. No skipping regression coverage.

### 4. Performance review
Evaluate:
* N+1 queries and database access patterns.
* Memory usage.
* Caching opportunities.
* Slow or complex paths.

On per-request or looped paths, check queries in loops, unbounded
queries or caches, missing indexes, whole-file loads and blocking calls without
timeouts. Give each finding's scale (rows, requests/s, bytes) or mark it
unknown; never invent benchmarks.

### Failure modes
For each new diagrammed path, name a realistic production failure, its test/error
handling coverage, and whether users see a clear error or a silent failure.

If any failure mode has no test AND no error handling AND would be silent, flag it as a **critical gap**.
