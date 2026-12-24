---
doc_id: vuoro-spend-controls
title: Spend controls by provider and execution route
purpose: observation
observed: 2026-12-23
lifecycle: draft
effective: 2026-12-23
subjects: [estate-enablement]
related: [vuoro-commitment-budget]
---

# Spend controls by provider and execution route

What limits spending on each route this estate uses or names, checked on
2026-12-23. The data is `packages/vuoro-budget/src/vuoro_budget/spend-controls.json`.
Everything between the markers below is generated from it; to change it, edit
the data and paste the output of `uv run vuoro-budget inventory`.

How to read it:

- **Control in effect** is what was shown to apply here. No provider account
  was opened, so a limit that a provider offers but nobody confirmed is listed
  under the route as something that can be configured, and the control is
  unknown.
- An **alert** tells someone. It stops nothing and is never counted as a cap.
- A **quota** stops work in its own unit, such as a usage window. It does not
  bound money, and several quotas here continue on paid credit when that is on.
- **Per-attempt cap** is a limit the caller can set for one run. Monthly limits
  are not per-attempt caps.
- Vendor statements come from public documentation on the date shown and can
  change.
- Each evidence line names the control it is about.
- Only public sources are cited.
- **Use** is `in-use`, `code-only` (code exists, use not established),
  or `not-evidenced`.

Hosted CI minutes and cluster resources are not execution routes for attempts
and are left out.

<!-- inventory:start -->
| Provider | Route | Use | Control in effect | Scope | Reporting delay | Per-attempt cap available |
| --- | --- | --- | --- | --- | --- | --- |
| anthropic | claude-code-interactive | in-use | usage quota, not a money cap | account usage window | unknown | none known |
| anthropic | claude-code-headless | in-use | usage quota, not a money cap | account usage window | unknown | claude -p --max-budget-usd |
| anthropic | claude-code-cloud | in-use | usage quota, not a money cap | account usage window | unknown | none known |
| anthropic | claude-routines | in-use | usage quota, not a money cap | account usage window | unknown | none known |
| anthropic | messages-api | code-only | control unknown | organization or workspace, calendar month | up to 24 h | none known |
| anthropic | managed-agents | code-only | control unknown | organization, calendar month | up to 24 h | session budget (max_list_cost) |
| openai | codex-cli | in-use | usage quota, not a money cap | account usage window | unknown | none known |
| openai | codex-cloud | in-use | usage quota, not a money cap | account usage window | unknown | none known |
| openai | api | not-evidenced | control unknown | project or organization, calendar month | unknown | none known |
| opencode | opencode-go | in-use | usage quota, not a money cap | account allowance: five-hour, weekly and monthly | unknown | none known |
| opencode | opencode-console | not-evidenced | control unknown | workspace or member, calendar month | unknown | none known |
| litellm | proxy | not-evidenced | control unknown | unknown | unknown | none known |
| local | llama-swap | in-use | control unknown | local workstation | unknown | none known |
| agy | cli | not-evidenced | control unknown | unknown | unknown | none known |

### anthropic: claude-code-interactive

- Can be configured (`usage-credit-limit`): hard cap (account, calendar month, usage credits only). A monthly spend limit on usage credits. It does not cover work inside the plan allowance.
- Bypass: Usage credits continue past the window when they are switched on.
- Bypass: Every other Claude surface signed in to the account draws on the same window.
- Bypass: Signing in with an API key moves the session to per-token billing.
- Unknown: Whether usage credits, auto-reload or a monthly spend limit are switched on for the account was not checked.
- Unknown: How long a crossed window takes to stop a running turn is not documented.
- Evidence (2026-11-03, about route): Interactive Claude Code answered a marker request; the record says this proves no quota or invoice. Source: bayleafwalker/agentops docs/evidence/2026-11-03-routing-estate.md
- Evidence (2026-12-23, about in-effect): Subscription plans stop at a session or weekly usage window that is shared across models and shows its reset time. Source: https://code.claude.com/docs/en/costs
- Evidence (2026-12-23, about usage-credit-limit): Usage credits continue past plan limits until the monthly spend limit is reached or the balance runs out with auto-reload off. Source: https://support.claude.com/en/articles/12429409-manage-extra-usage-for-paid-claude-plans
- Evidence (2026-12-23, about route): The session cost figure is computed locally at list price and is not the bill. Source: https://code.claude.com/docs/en/costs

### anthropic: claude-code-headless

- Can be configured (`usage-credit-limit`): hard cap (account, calendar month, usage credits only). A monthly spend limit on usage credits. It does not cover work inside the plan allowance.
- Overshoot of the per-attempt cap: Spend can pass the cap; the amount is not documented. The count is a list-price estimate, not the bill.
- Bypass: Resuming the session starts the flag's count again.
- Bypass: A process the run starts that launches its own claude is not documented as counted.
- Bypass: Usage credits continue past the window when they are switched on.
- Unknown: Whether usage credits, auto-reload or a monthly spend limit are switched on for the account was not checked.
- Unknown: No use of --max-budget-usd was found in agentops or lanectl.
- Unknown: The size of the overshoot in money is not documented.
- Evidence (2026-09-28, about route): The configured models were verified with claude -p --model probes. Source: bayleafwalker/agentops model-routing.json
- Evidence (2026-12-23, about in-effect): Subscription plans stop at a session or weekly usage window that is shared across models and shows its reset time. Source: https://code.claude.com/docs/en/costs
- Evidence (2026-12-23, about usage-credit-limit): Usage credits continue past plan limits until the monthly spend limit is reached or the balance runs out with auto-reload off. Source: https://support.claude.com/en/articles/12429409-manage-extra-usage-for-paid-claude-plans
- Evidence (2026-12-23, about attempt-cap): --max-budget-usd stops a print-mode run once estimated spend reaches the amount. Subagent spend counts. Spend can pass the cap. Source: https://code.claude.com/docs/en/cli-reference
- Evidence (2026-12-23, about attempt-cap): The flag compares a client-side cost estimate, which can differ from the bill, and does not count totals restored by --continue or --resume. Source: https://code.claude.com/docs/en/cli-reference

### anthropic: claude-code-cloud

- Bypass: A session keeps running after the machine that started it goes away.
- Bypass: Usage credits continue past the window when they are switched on.
- Unknown: The estate record says credit-billed and the vendor page says plan limits. Which pool pays was not verified.
- Unknown: Whether usage credits, auto-reload or a monthly spend limit are switched on for the account was not checked.
- Evidence (2026-09-27, about route): Cloud sessions are started with claude --cloud and described as credit-billed. Source: bayleafwalker/agentops docs/architecture/2026-09-27-agentic-ecosystem-and-split-horizon.md
- Evidence (2026-12-23, about in-effect): Cloud sessions share rate limits with all other Claude and Claude Code usage in the account; there is no separate charge for the VM. Source: https://code.claude.com/docs/en/claude-code-on-the-web

### anthropic: claude-routines

- Bypass: A schedule keeps starting sessions with no attempt or reservation behind them.
- Unknown: No per-run cap was found; the vendor page for routines was not read.
- Unknown: Whether usage credits, auto-reload or a monthly spend limit are switched on for the account was not checked.
- Evidence (2026-09-27, about route): Scheduled and fired hosted sessions are listed as an execution route. Source: bayleafwalker/agentops docs/architecture/2026-09-27-agentic-ecosystem-and-split-horizon.md
- Evidence (2026-09-26, about in-effect): Fired routines were observed to draw on the five-hour plan window. Source: bayleafwalker/agentops docs/dispatch/handoffs/2026-09-26-program-long-goal-handler.v2.md

### anthropic: messages-api

- Can be configured (`monthly-limit`): hard cap (organization or workspace, calendar month). A monthly spend limit in the Claude Console. It bounds the month, not one attempt.
- Can be configured (`email-alert`): alert only, does not stop spend. Email alerts. They stop nothing.
- Bypass: Another workspace or key in the organization is outside a workspace limit.
- Bypass: A limit on the default workspace may not count or stop some usage, including Console and Managed Agents usage.
- Unknown: Code calls this route; whether it is in current use was not established.
- Unknown: The organization's tier was not checked. A Custom tier has no monthly cap.
- Unknown: Whether an organization or workspace limit is set was not checked.
- Unknown: How quickly a crossed limit stops requests is not documented.
- Evidence (2026-12-23, about route): The game adapter calls the Messages API through the Anthropic SDK. Source: bayleafwalker/bindery-ra2-adapter docs/architecture/ra2-channel.md
- Evidence (2026-12-23, about monthly-limit): Start, Build and Scale tiers carry a monthly spend cap; at the cap requests return HTTP 429 until the next month. A lower limit set by the organization returns HTTP 400. Source: https://platform.claude.com/docs/en/api/rate-limits
- Evidence (2026-12-23, about email-alert): Email alerts at a chosen amount are a separate setting from a workspace spend limit. Source: https://platform.claude.com/docs/en/manage-claude/workspaces
- Evidence (2026-12-23, about route): Usage and cost data can take up to 24 hours to refresh, and values can change later with no fixed closing date. Source: https://platform.claude.com/docs/en/manage-claude/usage-cost-analytics-api

### anthropic: managed-agents

- Overshoot of the per-attempt cap: At most one model request per thread, plus the tool calls and running time of that request. List cost, not contracted price.
- Bypass: A budget can only be attached when the session is created; a session without one cannot get one later.
- Bypass: Removing the budget resumes the paused session with no cap.
- Bypass: A deployment copies its budget to each session, so it does not bound the deployment's total.
- Unknown: There is no public record of a registered agent.
- Unknown: The poller does not set a session budget.
- Evidence (2026-12-23, about route): The poller exists and has not been exercised against the vendor. Source: packages/vuoro-worker/README.md
- Evidence (2026-12-23, about attempt-cap): A session budget stops new model requests once list cost reaches it. It is checked between requests, so one request per thread can finish past it. Source: https://platform.claude.com/docs/en/managed-agents/budgets
- Evidence (2026-12-23, about route): Usage and cost data can take up to 24 hours to refresh, and values can change later. Source: https://platform.claude.com/docs/en/manage-claude/usage-cost-analytics-api

### openai: codex-cli

- Bypass: At the limit, eligible requests can automatically use credits already on the account.
- Bypass: A session with an API key is billed at API prices and is outside the plan allowance.
- Unknown: The plan, any credit balance and any credit purchase setting were not checked.
- Unknown: What happens to a running turn at the limit is not documented on the page read.
- Unknown: No per-run money cap was found.
- Evidence (2026-11-03, about route): Codex CLI is configured on the workstation and the development host. Source: bayleafwalker/agentops docs/evidence/2026-11-03-routing-estate.md
- Evidence (2026-12-23, about in-effect): Codex usage draws on the plan allowance; weekly limits may apply and some plans have a five-hour window. Source: https://learn.chatgpt.com/docs/pricing

### openai: codex-cloud

- Bypass: At the limit, eligible requests can automatically use credits already on the account.
- Bypass: Tasks run on hosted machines, so stopping the local client is not known to stop them.
- Unknown: The plan and any credit balance were not checked.
- Unknown: No per-task money cap was found.
- Evidence (2026-11-03, about route): A native cloud task reached READY and returned its marker. Source: bayleafwalker/agentops docs/evidence/2026-11-03-routing-estate.md
- Evidence (2026-12-23, about in-effect): Local messages and cloud chats share the plan's usage allowance; cloud tasks may use more of it. Source: https://learn.chatgpt.com/docs/pricing

### openai: api

- Can be configured (`project-hard-limit`): hard cap (project or organization, calendar month). Only with Enforce a hard limit switched on.
- Can be configured (`api-key-hard-limit`): hard cap (one API key, calendar month). A monthly hard limit in the settings of the key, where the project offers it. It bounds the month, not one attempt.
- Can be configured (`spend-alert`): alert only, does not stop spend. The default behaviour of a spend limit.
- Bypass: With the hard limit off, the limit is only an alert.
- Bypass: Other projects are outside a project limit.
- Bypass: A replaced or rotated key does not take over the limit; it has to be set again.
- Unknown: No use of this route was found in the estate records read.
- Unknown: Whether a limit exists and whether it is enforced was not checked.
- Unknown: The enforcement delay is not quantified.
- Evidence (2026-12-23, about spend-alert): A spend limit alerts at 100 percent by default, and requests continue. Source: https://help.openai.com/en/articles/9186755-managing-projects-in-the-api-platform
- Evidence (2026-12-23, about project-hard-limit): Requests fail after tracked spending reaches the limit only when Enforce a hard limit is on. Enforcement is not instantaneous and spending can pass the limit. Source: https://help.openai.com/en/articles/9186755-managing-projects-in-the-api-platform
- Evidence (2026-12-23, about api-key-hard-limit): Where available, a key can have a monthly hard limit in USD. After enforcement takes effect its requests fail with HTTP 429. Enforcement can take time, so spend can exceed the amount. Source: https://help.openai.com/en/articles/9186755-managing-projects-in-the-api-platform

### opencode: opencode-go

- Bypass: With Use balance on, requests past the allowance fall back to pay-as-you-go balance instead of being blocked.
- Bypass: Free models continue past the limit.
- Bypass: Interactive use and other hosts draw on the same allowance.
- Unknown: Whether Use balance is on was not checked.
- Unknown: How fast the usage meter updates is not documented.
- Unknown: lanectl reserves output tokens against its own estimate of this allowance. That limits what lanectl starts; it stops nothing at the provider.
- Evidence (2026-11-03, about route): OpenCode Go models answered on the workstation and the development host. Source: bayleafwalker/agentops docs/evidence/2026-11-03-routing-estate.md
- Evidence (2026-12-23, about in-effect): The allowance has five-hour, weekly and monthly limits; a used-up meter reads rate-limited. Models share the allowance. Source: https://opencode.ai/docs/go/

### opencode: opencode-console

- Can be configured (`console-budget`): hard cap (workspace or member, calendar month). A budget in the OpenCode Console.
- Bypass: Auto top-up buys more credit when the balance runs low.
- Bypass: OpenCode Go falls back to this balance when Use balance is on.
- Unknown: Whether any budget or auto top-up is set was not checked.
- Unknown: No direct use of this route was found in the estate records read.
- Evidence (2026-12-23, about route): Pay-as-you-go balance, charged per request, with optional auto top-up. Source: https://opencode.ai/docs/zen/
- Evidence (2026-12-23, about console-budget): With a budget set, new requests are rejected with HTTP 429 at the limit. Requests in progress finish, so spend can end slightly above it. Source: https://opencode.ai/docs/console/budgets/

### litellm: proxy

- Bypass: Not checked, because no use was found.
- Unknown: The vendor pages read did not say how a key budget is enforced at request time, so no control is claimed.
- Evidence (2026-12-23, about route): No record of a LiteLLM deployment was found there. Source: Text search of the public bayleafwalker/agentops and bayleafwalker/vuoro repositories

### local: llama-swap

- Bypass: Any process on the workstation can call the endpoint directly.
- Unknown: Energy, hardware and opportunity cost are not measured. The cost is unknown, not zero.
- Unknown: No public record says whether anything limits use of this route.
- Evidence (2026-11-03, about route): The local worker-fast model served a bounded clerical pilot. Source: bayleafwalker/agentops docs/evidence/2026-11-03-routing-estate.md

### agy: cli

- Bypass: Not checked.
- Unknown: Provider, billing route and controls were not established.
- Evidence (2026-09-27, about route): Named among the installed harnesses, with no provider, account or run recorded. Source: bayleafwalker/agentops docs/architecture/2026-09-27-agentic-ecosystem-and-split-horizon.md
<!-- inventory:end -->
