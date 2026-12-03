# AGENTS.md: <PROJECT_NAME> · BFF + Client

Global rules for every AI coding agent (and human) working in this repository.
Claude Code loads this file through `CLAUDE.md`. Other agents read it
directly, per the [agents.md](https://agents.md/) convention. A nested
`AGENTS.md` inside a package may add rules for that package, and the closest
file wins on conflict. These global rules still apply where it is silent.

## Project

| ITEM      | VALUE                                                                                                |
| :-------- | :--------------------------------------------------------------------------------------------------- |
| Client    | <PROJECT_NAME> (insurance: policies, claims, payments)                                               |
| Shape     | **BFF** (Backend for Frontend) in front of core services + **client app** (web and/or mobile)        |
| Stack     | **Open.** Each package declares its own language, framework and tooling. Nothing here assumes one.   |
| Data      | Policyholder personal, financial and health data = **PII**. Treat every change as security-relevant. |
| Telemetry | Automatic, per session and task, in `metrics.json` (skill `metrics-tracker`)                         |

### Commands

There is no universal command set. Each package documents its real commands in
its own `README.md` under a `## Commands` table (install, dev, lint,
typecheck, test, build) and keeps them runnable from a clean checkout.

- Discover commands from the package manifest and README. Never invent one.
  If a command you need does not exist, add it to the manifest, verify it and
  document it in the same change.
- A package that ships without lint, typecheck (where the language has one)
  and test commands is incomplete.

---

## 1. Architecture: hexagonal, feature-first

Both the BFF and the client are organized by **feature**. Each feature is split
into three layers: **domain**, **data** and **presentation**. Dependencies
point inward only: presentation → domain ← data.

### Canonical layout

Adapt file casing and extensions to the language's idiom (`snake_case.py`,
`PascalCase.kt`, `camelCase.ts`). The **roles and boundaries are fixed**.

```
src/
  features/<feature>/
    domain/
      entities/       <entity>.entity        immutable domain objects, invariants
      ports/          <name>.port            contracts the domain depends on (interfaces/protocols/traits)
      use_cases/      <verb_noun>.use_case   one business operation each, delegates through ports
      services/       pure functions: calculation/validation, no ports, no I/O
      <feature>.types                        feature-wide contracts
      <feature>.consts                       feature constants
    data/
      models/         <name>.model           DTOs: exact shape of the API/DB/upstream payload
      mappers/        <name>.mapper          pure model ⇄ entity conversion
      datasources/    <name>.datasource      raw I/O: HTTP, SQL, queues, files, clocks
      adapters/       <name>.adapter         implement ports by orchestrating datasource + mapper
    presentation/
      (BFF)    controllers/handlers, routes, request/response schemas
      (client) screens|pages, components, view-models|hooks|state, routes|navigation
  core/                                      cross-cutting "feature" with the same three layers
    domain/ data/ presentation/
  composition root                           DI container / app bootstrap: the ONLY place that wires
                                             adapters into ports
test/                                        mirrors src/ exactly
```

### Layer rules

- **Domain** is pure: no framework, ORM, HTTP client, UI toolkit, logger
  implementation or environment access. It runs in a unit test with no
  mocks except ports.
- **Entities** are immutable. For partial updates, distinguish _omitted_ from
  _explicitly null_ (sentinel/Option/`undefined` vs `null`, whatever the
  language offers) and test all three cases.
- **Ports** are owned by the domain that consumes them. Clocks, ID
  generators, randomness, file system, processes and network are external
  mechanisms and go behind ports.
- **Adapters** contain no transport constants, DTOs, parsing helpers or raw
  I/O. They delegate to datasources and mappers. One artefact per file.
- **Mappers** are the only place where DTOs and entities meet. DTOs never
  cross into domain or presentation.
- **Presentation** validates and narrows input at the boundary, invokes a use
  case, and maps the result to a response or view state. A controller never
  casts a raw body to a domain type, and a screen never calls a datasource.
- **Cross-feature:** a feature may import another feature's _ports and
  entities_ only, never its adapters, datasources or presentation.
- **Composition root:** datasources and adapters are singletons, use cases
  are factories. Controllers receive a narrow dependency contract, not the
  whole container.

### BFF ↔ client contract

- The **BFF owns the contract** the client consumes, as a versioned,
  machine-readable schema (OpenAPI, GraphQL SDL or protobuf) committed in the
  repo. A response shape change without a schema change is a defect.
- The client talks **only to the BFF**. It never calls core services or third
  parties directly, and core DTOs never leak into client types: the BFF maps
  them into screen-oriented contracts.
- Errors use one shape everywhere: **RFC 9457 `application/problem+json`**
  (`type`, `title`, `status`, `detail`, `instance`, plus a `code` and the
  `correlationId`). There are no stack traces or upstream bodies in
  responses.
- Every BFF → core call has an explicit timeout. Retries apply only to
  idempotent operations, with exponential backoff and jitter. Use a circuit
  breaker for flaky dependencies.
- Mutations (quotes, claims, payments) accept an **`Idempotency-Key`**. Lists
  are paginated with an enforced maximum page size.
- Additive changes are preferred. Breaking changes need a new version, and
  the old version stays until the client no longer uses it.
- The client handles **every** state of every call (loading, empty, error by
  class, success, offline/stale) with a visible recovery path. It guards
  mutations against double submission.

---

## 2. Code conventions (any language)

- **Strict typing.** Enable the strictest mode the language/tooling offers.
  No escape hatches: no `any`, unchecked casts, `dynamic`, raw
  `Object`/`interface{}` without narrowing, non-null assertions on external
  data, or `ignore` pragmas. Untrusted values enter as the language's
  "unknown" type and are validated before use.
- Fix type and lint errors; never suppress them. A rule is disabled only with
  a comment explaining why, in the same change, and reviewers will challenge
  it.
- Use finite unions or sealed types for variants instead of free strings.
  Constants live in `*.consts` files. Exported contracts live in `*.types`
  files.
- Naming follows the language idiom. Constants are `UPPER_SNAKE_CASE`
  everywhere. Files are named by role suffix (`.entity`, `.port`,
  `.use_case`, `.mapper`, `.adapter`, `.datasource`, `.model`).
- **No speculative code.** Don't add dependencies, abstractions,
  configuration or "future" hooks without a current use case. Prefer the
  standard library and platform features. A new dependency needs a reason in
  the PR, and it must be pinned and license-compatible.
- Comments explain _why_, not _what_. No commented-out code. No new
  `TODO`/`FIXME` without a ticket reference.
- Database migrations are additive and preserve data. Never edit a shipped
  migration and never drop a table holding production data.

### Client UI

- Styles come from design tokens (color, spacing, type, radius) defined in
  one place. No hard-coded values in components.
- When a design exists (`design/screens/<screen>@<width>.png`, optional
  `design/design.md`), the implementation must match it **identically**. When
  none exists, the UI must avoid generic AI-made patterns (see the
  `ui-verification` skill checklist).
- Accessibility floor: WCAG AA contrast, labelled controls, visible focus,
  logical tab order, 44×44 touch targets on mobile, `prefers-reduced-motion`
  respected.
- User-facing copy lives in i18n resources. Spanish (es-AR) is the default
  locale.

### Tests

The `test/` tree mirrors `src/`. By layer:

| LAYER                           | HOW                                                                                                                  |
| :------------------------------ | :------------------------------------------------------------------------------------------------------------------- |
| Use cases                       | Mock **only** the port; assert delegation and that unrelated port methods are never called                           |
| Domain services, mappers, utils | Pure unit tests, no mocks                                                                                            |
| Entities                        | Invariants + the omitted / value / explicit-null cases for updates                                                   |
| Datasources (BFF)               | Against a real ephemeral DB/container or an in-memory equivalent that runs the real schema and migrations            |
| Migrations                      | Open at the previous version, insert, migrate, assert data survived                                                  |
| Contract                        | Schema validation of BFF responses + client decoding of recorded fixtures                                            |
| UI                              | Behavior through accessible queries (role, label, text) and realistic user events; cover loading/empty/error/success |
| Security-relevant paths         | A regression test for authz (A cannot access B), input validation and idempotency                                    |

Test fixtures use **synthetic** data only. Real DNI, CUIT, card or policy
numbers never appear in the repo.

---

## 3. Security and PII (non-negotiable)

These are trust-boundary rules, not style preferences, and they are not
traded for brevity.

- **Never log PII, secrets or tokens.** Mask DNI/CUIT/CUIL, policy numbers,
  CBU/card numbers (last 4 at most), emails and phones in logs, errors,
  analytics and crash reports. Health data is never logged.
- **Authorization on every object access.** Every id received from a client
  is checked for ownership against the authenticated subject in the BFF
  (prevents BOLA). Role checks happen server-side only.
- **Minimum data:** endpoints return only the fields the screen needs. No
  wholesale forwarding of upstream payloads, and no mass assignment from
  request bodies.
- **Secrets** come from environment / secret manager only. They are never in
  code, client bundles, mobile binaries or fixtures. No endpoint returns a
  secret.
- **Tokens:** short-lived access tokens, rotating refresh tokens, revocation
  on logout. On mobile they live in Keychain/Keystore; on web, in httpOnly
  Secure SameSite cookies. Never in localStorage, URLs or logs.
- **Transport:** TLS everywhere. Strict CORS allowlist (never `*` with
  credentials). Security headers on.
- **Traceability:** every request carries a `correlationId` propagated
  BFF → core and returned in errors. Security-relevant actions (login, data
  access, payments, claim changes) produce an audit event with no PII
  payload.
- **Input** is validated at every trust boundary with allowlists. No string
  concatenation into queries, commands, URLs or templates.
- **Dependencies** are pinned and audited. A known-vulnerable dependency at
  HIGH or above blocks the change.

---

## 4. Agentic environment

| ARTEFACT                                    | ROLE                                                                         |
| :------------------------------------------ | :--------------------------------------------------------------------------- |
| `AGENTS.md` (this file)                     | Global rules and the mandatory workflow. Part of every review's Spec.        |
| `.claude/skills/metrics-tracker/`           | Hook-driven telemetry → `metrics.json` (execution time, review time, tokens) |
| `.claude/skills/ui-verification/`           | Playwright procedure: design fidelity or anti-AI-slop audit                  |
| `.claude/agents/fresh-eyes-validator.md`    | Independent coherence check BFF ↔ client + gates → PASS/FAIL                 |
| `.claude/agents/ui-visual-verifier.md`      | Rendered-UI verification with Playwright → PASS/FAIL                         |
| `.claude/agents/adversarial-code-review.md` | Red-team Critic (OWASP API/Mobile, PII, races, coupling, debt) → PASS/FAIL   |

**Tooling constraint:** Serena (and any other code-intelligence MCP) is
**not available** in the target environment. Don't depend on `mcp__serena__*`
tools. Navigate code with Read/Grep/Glob and the language's own tooling, and
do all UI verification with Playwright.

---

## 5. Mandatory workflow

Every task that changes code follows this loop. Skipping a step means the
task is not done.

1. **Understand.** Restate the requirement as atomic, observable acceptance
   criteria. Read the code the change touches before deciding anything. For
   non-trivial work, write a short plan first (files, layers, contract
   changes).
2. **Implement** following §1–§3: contract/schema first when the API changes,
   then domain → data → presentation, with tests per layer.
3. **Quality gates (deterministic).** Run each touched package's lint,
   typecheck and tests. Everything must be green before review. Never weaken
   a test or a rule to get there.
4. **Fresh-eyes review.** Invoke the `fresh-eyes-validator` subagent with the
   requirement and the changed files. If the change touched UI, invoke
   `ui-visual-verifier` **in parallel** with the app URL, the affected
   screens and the design reference if one exists.
5. **Adversarial review.** Invoke the `adversarial-code-review` subagent with
   the Spec (requirement + AGENTS.md) and the diff. Do not give it your
   reasoning or justifications. Its isolation is the point.
6. **Remediate and loop.** Treat the FAIL findings as a new task: fix them,
   rerun step 3, then rerun the reviewers that failed, passing the previous
   findings so they verify each one. Repeat until every reviewer returns
   PASS. Never argue a CRITICAL/HIGH finding away. If you believe it is a
   false positive, show the evidence to the human and let them decide.
7. **Close.** Report to the human: what changed, the gate results, each
   reviewer's verdict, and any accepted non-blocking findings. The human's
   acceptance is the final gate.

Reviewers are read-only by design. Never give them edit tools, and never let
the agent that wrote the code act as its own reviewer.

### Definition of Done

- [ ] Every acceptance criterion is implemented and covered by a test
- [ ] Lint, typecheck and tests are green in every touched package
- [ ] The contract schema is updated and consistent on both sides (if the API
      changed)
- [ ] `fresh-eyes-validator` → **PASS**
- [ ] `ui-visual-verifier` → **PASS** (if UI changed)
- [ ] `adversarial-code-review` → **PASS** (no open CRITICAL/HIGH)
- [ ] No PII, secrets or tokens in code, logs, fixtures or `metrics.json`
- [ ] The task appears in `metrics.json` (automatic; `metrics.py validate`
      passes)

---

## 6. Telemetry

`metrics.json` (versioned) is written **only** by the `metrics-tracker` hooks
(`SessionStart`, `UserPromptSubmit`, `Stop` in `.claude/settings.json`). Do not
edit it by hand. Use `python3 .claude/skills/metrics-tracker/scripts/metrics.py
report` to read it and `… validate` to check it. Prompts are stored redacted
and truncated. If you notice PII in a stored prompt, report it and add the
missing pattern to the redaction list.
